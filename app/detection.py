"""Anomaly detection: a normal-behaviour model per machine.

1. **Expected value of each sensor** given the operating point: linear regression on the load and
   on a slow (thermally lagged) load, fitted on healthy operation. The residual, divided by its
   normal spread, says *how many σ* a reading deviates — this is what makes alarms explainable.
2. **Isolation Forest** on the residual pattern (instantaneous + smoothed residuals + short-term
   fluctuation of vibration/pressure/speed). Its threshold is calibrated on held-out healthy data
   for a target rate of anomalous ticks; an alarm also needs several consecutive ticks.
3. **Health index** (0–100) from the smoothed deviations, and a **remaining-time estimate** from
   its trend.
"""

from __future__ import annotations

import hashlib
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest

from .assets import Asset
from .simulator import DT_SECONDS, TAU, AssetSimulator

SMOOTH = 5          # ticks averaged for the smoothed residual
FLUCT_WINDOW = 10   # ticks for the short-term variability
FLUCT_HOLD = 20     # ticks an intermittent fluctuation (impacts) stays as diagnostic evidence
MONITOR_WARMUP = 60 # ticks before alarms are evaluated: the model's thermal state must settle
CRITICAL_HEALTH = 25.0


def fluct_stat(window: np.ndarray) -> np.ndarray:
    """Short-term variability that ignores slow trends: spread of the tick-to-tick changes.

    A rising level (imbalance, overheating…) does not inflate it; intermittent impacts or an
    unstable signal (bearing damage, cavitation, belt slip) do.
    """
    return np.diff(window, axis=0).std(axis=0) / np.sqrt(2.0)


@dataclass
class Evaluation:
    score: float                    # anomaly score; 1.0 = decision threshold
    index: float                    # same on a 0–100 scale: 0 = typical healthy operation, 100 = threshold
    z: dict[str, float]             # explanation channels (σ), smoothed
    evidence: dict[str, float]      # same, with fluctuations held over FLUCT_HOLD ticks (diagnosis input)
    expected: dict[str, float]      # expected sensor values at this operating point
    health: float                   # 0–100
    ready: bool                     # False during the monitoring warm-up (no alarm evaluation)
    rul_hours: float | None         # estimated time before health reaches the critical level
    rul_confidence: str | None
    features: np.ndarray = field(repr=False, default=None)


class StreamState:
    """Per-machine rolling state, so the same code runs live and in the benchmark."""

    def __init__(self, n_sensors: int, n_fluct: int):
        self.load_slow: float | None = None
        self.ticks = 0
        self.residuals: deque[np.ndarray] = deque(maxlen=max(SMOOTH, FLUCT_WINDOW))
        self.fluct_hist: deque[np.ndarray] = deque(maxlen=FLUCT_HOLD)
        self.health: float = 100.0
        self.health_hist: deque[float] = deque(maxlen=48)


class AssetModel:
    def __init__(self, asset: Asset, seed: int = 7, far_target: float = 0.005):
        self.asset = asset
        self.seed = seed
        self.far_target = far_target
        self.keys = [s.key for s in asset.sensors]
        self.fluct_idx = [self.keys.index(k) for k in asset.fluctuation]
        self.alpha_slow = 1.0 / TAU[asset.kind]
        self.coef: np.ndarray | None = None      # (n_sensors, 3) for [1, L, L_slow]
        self.sigma: np.ndarray | None = None
        self.fluct_mu: np.ndarray | None = None
        self.fluct_sd: np.ndarray | None = None
        self.forest: IsolationForest | None = None
        self.threshold: float = 1.0
        self.score_ref: float = 0.8     # median healthy score, relative to the threshold
        self.training: dict = {}

    # -- training --------------------------------------------------------------------------
    def fit(self, n_ticks: int = 7200, warmup: int = 120) -> "AssetModel":
        sim = AssetSimulator(self.asset, np.random.default_rng(self.seed))
        for _ in range(warmup):
            sim.step()
        loads, values = [], []
        for _ in range(n_ticks):
            r = sim.step()
            loads.append(r["load"])
            values.append([r["values"][k] for k in self.keys])
        L = np.array(loads)
        Y = np.array(values)
        L_slow = np.empty_like(L)
        acc = L[0]
        for i, l in enumerate(L):
            acc += self.alpha_slow * (l - acc)
            L_slow[i] = acc
        X = np.column_stack([np.ones_like(L), L, L_slow])
        self.coef = np.linalg.lstsq(X, Y, rcond=None)[0].T
        resid = Y - X @ self.coef.T
        self.sigma = resid.std(axis=0, ddof=3)

        # Normal level of the short-term fluctuation, to express it in σ as well.
        Z = resid / self.sigma
        rolling = np.array([fluct_stat(Z[i - FLUCT_WINDOW + 1: i + 1, self.fluct_idx])
                            for i in range(FLUCT_WINDOW, len(Z))])
        self.fluct_mu, self.fluct_sd = rolling.mean(axis=0), rolling.std(axis=0)

        # Features of the healthy sequence through the streaming code path.
        feats = self.features_for(L, Y)
        split = int(len(feats) * 0.7)
        self.forest = IsolationForest(n_estimators=200, max_samples=256, random_state=self.seed)
        self.forest.fit(feats[:split])
        raw_cal = -self.forest.score_samples(feats[split:])
        self.threshold = float(np.quantile(raw_cal, 1 - self.far_target))
        self.score_ref = float(np.median(raw_cal) / self.threshold)
        self.training = {"ticks": n_ticks, "fit_samples": split, "calibration_samples": len(feats) - split,
                         "features": int(feats.shape[1]), "far_target": self.far_target,
                         "r2": {k: round(float(1 - resid[:, i].var() / Y[:, i].var()), 3) for i, k in enumerate(self.keys)}}
        return self

    def features_for(self, loads, values) -> np.ndarray:
        state = self.new_state()
        out = []
        for l, v in zip(loads, values):
            f, *_ = self._features(state, float(l), np.asarray(v, float))
            out.append(f)
        return np.array(out[max(SMOOTH, FLUCT_WINDOW):])

    # -- streaming ---------------------------------------------------------------------------
    def new_state(self) -> StreamState:
        return StreamState(len(self.keys), len(self.fluct_idx))

    def expected(self, load: float, load_slow: float) -> np.ndarray:
        return self.coef @ np.array([1.0, load, load_slow])

    def _features(self, state: StreamState, load: float, v: np.ndarray):
        state.load_slow = load if state.load_slow is None else state.load_slow + self.alpha_slow * (load - state.load_slow)
        exp = self.expected(load, state.load_slow)
        z_now = (v - exp) / self.sigma
        state.residuals.append(z_now)
        recent = np.array(state.residuals)
        z_smooth = recent[-SMOOTH:].mean(axis=0)
        window = recent[-FLUCT_WINDOW:, self.fluct_idx]
        fluct = ((fluct_stat(window) - self.fluct_mu) / self.fluct_sd if len(window) >= 4
                 else np.zeros(len(self.fluct_idx)))
        return np.concatenate([z_now, z_smooth, fluct]), exp, z_smooth, fluct

    def update(self, state: StreamState, load: float, values: dict[str, float], raw_score: float | None = None) -> Evaluation:
        v = np.array([values[k] for k in self.keys], float)
        state.ticks += 1
        feats, exp, z_smooth, fluct = self._features(state, load, v)
        if raw_score is None:
            raw_score = float(-self.forest.score_samples(feats.reshape(1, -1))[0])
        channels = {k: float(z) for k, z in zip(self.keys, z_smooth)}
        fluct_keys = [f"{self.keys[i]}_fluct" for i in self.fluct_idx]
        channels.update({k: float(z) for k, z in zip(fluct_keys, fluct)})
        state.fluct_hist.append(fluct)
        held = np.max(np.array(state.fluct_hist), axis=0)
        evidence = {**channels, **{k: float(z) for k, z in zip(fluct_keys, held)}}
        health = self._health(state, channels)
        rul, conf = self._rul(state)
        score = raw_score / self.threshold
        return Evaluation(score=score, index=max(0.0, (score - self.score_ref) / (1 - self.score_ref) * 100),
                          z=channels, evidence=evidence,
                          expected={k: float(e) for k, e in zip(self.keys, exp)},
                          health=health, ready=state.ticks > MONITOR_WARMUP,
                          rul_hours=rul, rul_confidence=conf, features=feats)

    def raw_scores(self, feature_matrix: np.ndarray) -> np.ndarray:
        """Batch scoring (benchmark): identical to calling ``update`` tick by tick."""
        return -self.forest.score_samples(feature_matrix)

    # -- health & remaining time ---------------------------------------------------------------
    @staticmethod
    def _health(state: StreamState, channels: dict[str, float]) -> float:
        # Deviations beyond 1.5σ, log-compressed (σ units grow fast) and combined over channels.
        # Fluctuation channels are one-sided: a calmer-than-usual signal is not a defect.
        dev = np.array([np.log1p(max((max(z, 0.0) if k.endswith("_fluct") else abs(z)) - 1.5, 0.0))
                        for k, z in channels.items()])
        d = float(np.sqrt(np.sum(dev ** 2)))
        instant = 100.0 / (1.0 + (d / 3.4) ** 2)
        state.health += 0.12 * (instant - state.health)
        state.health_hist.append(state.health)
        return state.health

    @staticmethod
    def _rul(state: StreamState, critical: float = CRITICAL_HEALTH):
        h = np.array(state.health_hist)
        if len(h) < 24 or h[-1] > 92:
            return None, None
        t = np.arange(len(h))
        slope, intercept = np.polyfit(t, h, 1)
        if slope > -0.08:
            return None, None
        fit = slope * t + intercept
        r2 = 1 - np.sum((h - fit) ** 2) / max(np.sum((h - h.mean()) ** 2), 1e-9)
        ticks_left = max(0.0, (h[-1] - critical) / -slope)
        conf = "élevée" if r2 > 0.9 else "moyenne" if r2 > 0.7 else "faible"
        return round(ticks_left * DT_SECONDS / 3600, 2), conf


# ----------------------------------------------------------------------------------------------
# Alarm logic (ISA-18.2 inspired: on-delay, hysteresis, acknowledgement handled by the store)
# ----------------------------------------------------------------------------------------------
@dataclass
class AlarmConfig:
    on_delay: int = 5           # consecutive ticks (2.5 min) above threshold before raising
    off_delay: int = 12         # consecutive ticks below the reset level before clearing
    reset_level: float = 0.8    # hysteresis on the anomaly score
    limit_on_delay: int = 2


class AlarmLogic:
    """Turns per-tick evaluations into alarm raise/clear events for one machine."""

    def __init__(self, asset: Asset, config: AlarmConfig | None = None):
        self.asset = asset
        self.cfg = config or AlarmConfig()
        self.ai_active = False
        self._above = 0
        self._below = 0
        self.limit_active: dict[str, bool] = {s.key: False for s in asset.sensors}
        self._limit_count: dict[str, int] = {s.key: 0 for s in asset.sensors}
        self._limit_clear: dict[str, int] = {s.key: 0 for s in asset.sensors}

    def step(self, score: float, values: dict[str, float]) -> list[dict]:
        events = []
        if not self.ai_active:
            self._above = self._above + 1 if score > 1.0 else 0
            if self._above >= self.cfg.on_delay:
                self.ai_active, self._below = True, 0
                events.append({"type": "raise", "kind": "ai"})
        else:
            self._below = self._below + 1 if score < self.cfg.reset_level else 0
            if self._below >= self.cfg.off_delay:
                self.ai_active, self._above = False, 0
                events.append({"type": "clear", "kind": "ai"})
        for s in self.asset.sensors:
            v = values[s.key]
            beyond = (s.high is not None and v > s.high) or (s.low is not None and v < s.low)
            deadband = 0.02 * (s.scale[1] - s.scale[0])
            inside = ((s.high is None or v < s.high - deadband) and (s.low is None or v > s.low + deadband))
            if not self.limit_active[s.key]:
                self._limit_count[s.key] = self._limit_count[s.key] + 1 if beyond else 0
                if self._limit_count[s.key] >= self.cfg.limit_on_delay:
                    self.limit_active[s.key], self._limit_clear[s.key] = True, 0
                    events.append({"type": "raise", "kind": "limit", "sensor": s.key,
                                   "direction": "high" if s.high is not None and v > s.high else "low"})
            else:
                self._limit_clear[s.key] = self._limit_clear[s.key] + 1 if inside else 0
                if self._limit_clear[s.key] >= 5:
                    self.limit_active[s.key], self._limit_count[s.key] = False, 0
                    events.append({"type": "clear", "kind": "limit", "sensor": s.key})
        return events

    def reset(self) -> None:
        self.__init__(self.asset, self.cfg)


# ----------------------------------------------------------------------------------------------
# Model cache: training takes a few seconds per machine, the result is reused between runs.
# ----------------------------------------------------------------------------------------------
def fingerprint(asset: Asset) -> str:
    """Changes whenever the plant model, the simulator or the detection code changes."""
    here = Path(__file__).resolve().parent
    h = hashlib.sha256(asset.id.encode())
    for name in ("assets.py", "simulator.py", "detection.py"):
        h.update((here / name).read_bytes())
    return h.hexdigest()[:16]


def load_or_fit(asset: Asset, cache_dir: Path | None = None) -> AssetModel:
    if cache_dir is None:
        return AssetModel(asset).fit()
    path = Path(cache_dir) / f"{asset.id}-{fingerprint(asset)}.joblib"
    if path.exists():
        try:
            return joblib.load(path)
        except Exception:  # corrupted or incompatible cache: retrain
            path.unlink(missing_ok=True)
    model = AssetModel(asset).fit()
    path.parent.mkdir(parents=True, exist_ok=True)
    for old in path.parent.glob(f"{asset.id}-*.joblib"):
        old.unlink(missing_ok=True)
    joblib.dump(model, path)
    return model
