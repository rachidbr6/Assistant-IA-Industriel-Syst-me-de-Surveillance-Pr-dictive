"""Physics-inspired simulation of the plant's sensors, with progressive fault injection.

Each tick represents ``DT_SECONDS`` of plant time. Machine load follows the production
schedule; sensors respond to load (temperatures through a first-order thermal lag) and to the
active fault, whose severity grows from 0 to 1 over its development time. The simulator also
returns the ground truth (fault and severity), used only by the benchmark — never by the model.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .assets import ASSETS, Asset

DT_SECONDS = 30


@dataclass
class ActiveFault:
    key: str
    onset: int            # tick at which degradation starts
    ramp: int             # ticks to reach full severity
    exponent: float = 1.6 # > 1: slow start, accelerating degradation

    def severity(self, tick: int) -> float:
        if tick < self.onset:
            return 0.0
        return min(1.0, (tick - self.onset) / self.ramp) ** self.exponent


# Thermal time constants (ticks) and load-schedule periods per kind.
TAU = {"pump": 18, "compressor": 22, "conveyor": 30, "fan": 18}
PERIOD = {"pump": 260, "compressor": 200, "conveyor": 150, "fan": 320}


class AssetSimulator:
    def __init__(self, asset: Asset, rng: np.random.Generator, phase: float = 0.0):
        self.asset = asset
        self.rng = rng
        self.phase = phase
        self.load = 0.8
        self.tick = 0
        self.fault: ActiveFault | None = None
        self.temp = self._means(self.load, 0.0)[0]

    # -- fault control -------------------------------------------------------------------------
    def inject(self, key: str, ramp: int = 160, exponent: float = 1.6, delay: int = 0) -> ActiveFault:
        if key not in self.asset.faults:
            raise ValueError(f"{self.asset.id} has no fault mode {key!r}")
        self.fault = ActiveFault(key, self.tick + delay, max(10, int(ramp)), exponent)
        return self.fault

    def repair(self) -> None:
        self.fault = None

    def severity(self) -> float:
        return self.fault.severity(self.tick) if self.fault else 0.0

    # -- dynamics ------------------------------------------------------------------------------
    def _load_target(self) -> float:
        period = PERIOD[self.asset.kind]
        return 0.78 + 0.12 * math.sin(2 * math.pi * self.tick / period + self.phase)

    def _means(self, L: float, s: float):
        """Equilibrium temperature, sensor means and noise sigmas for load L and severity s."""
        kind, f = self.asset.kind, (self.fault.key if self.fault and s > 0 else None)
        m: dict[str, float] = {}
        sd: dict[str, float] = {}
        if kind == "pump":
            t_eq = 44 + 14 * L
            m.update(flow=95 + 100 * (L - 0.55), pressure=6.1 - 1.2 * (L - 0.55), current=26 + 20 * L, vib=1.5 + 1.0 * L)
            sd.update(flow=1.4, pressure=0.045, current=0.35, vib=0.10)
            if f == "bearing_wear":
                m["vib"] += 6.0 * s ** 1.3; t_eq += 16 * s ** 2; m["current"] += 0.5 * s
            elif f == "misalignment":
                m["vib"] += 4.8 * s; t_eq += 7 * s; m["current"] += 3.2 * s
            elif f == "cavitation":
                m["pressure"] -= 1.7 * s; sd["pressure"] += 0.22 * s
                m["flow"] -= 38 * s; sd["flow"] += 4 * s
                m["vib"] += 1.6 * s; sd["vib"] += 0.6 * s
                m["current"] -= 4.5 * s; sd["current"] += 0.6 * s
        elif kind == "compressor":
            t_eq = 68 + 20 * L
            m.update(pressure=7.0 + 0.12 * math.sin(2 * math.pi * self.tick / 14), current=38 + 58 * L, vib=2.0 + 0.8 * L)
            sd.update(pressure=0.04, current=0.7, vib=0.12)
            if f == "overheating":
                t_eq += 30 * s ** 1.2; m["current"] += 5 * s
            elif f == "air_leak":
                m["pressure"] -= 0.9 * s; m["current"] += 16 * s; t_eq += 3 * s
            elif f == "bearing_wear":
                m["vib"] += 6.0 * s ** 1.3; t_eq += 6 * s ** 2
        elif kind == "conveyor":
            t_eq = 32 + 38 * L
            m.update(speed=32.0, current=8.5 + 8 * L, vib=1.1 + 0.5 * L)
            sd.update(speed=0.12, current=0.18, vib=0.08)
            if f == "overload":
                m["current"] += 6.5 * s; t_eq += 42 * s; m["speed"] -= 0.6 * s
            elif f == "belt_slip":
                m["speed"] -= 6.0 * s; sd["speed"] += 0.9 * s; m["current"] -= 2.2 * s; m["vib"] += 0.9 * s
            elif f == "bearing_wear":
                m["vib"] += 3.6 * s ** 1.3; t_eq += 8 * s ** 2
        elif kind == "fan":
            t_eq = 42 + 8 * L
            m.update(airflow=16500 + 6000 * (L - 0.55) / 0.45, current=11 + 11 * L, vib=1.9 + 0.6 * L)
            sd.update(airflow=120, current=0.22, vib=0.12)
            if f == "imbalance":
                m["vib"] += 6.5 * s; m["current"] += 0.6 * s; t_eq += 4 * s
            elif f == "filter_clogging":
                m["airflow"] -= 6500 * s; m["current"] -= 4.2 * s; t_eq += 3 * s
            elif f == "bearing_wear":
                m["vib"] += 6.0 * s ** 1.3; t_eq += 14 * s ** 2
        else:  # pragma: no cover
            raise ValueError(kind)
        return t_eq, m, sd

    def step(self) -> dict:
        """Advance one tick; returns measured values, load and ground truth."""
        self.tick += 1
        rng = self.rng
        self.load = float(np.clip(self.load + 0.08 * (self._load_target() - self.load) + 0.015 * rng.standard_normal(), 0.55, 1.0))
        s = self.severity()
        t_eq, means, sigmas = self._means(self.load, s)
        self.temp += (t_eq - self.temp) / TAU[self.asset.kind] + 0.05 * rng.standard_normal()
        values = {"temp": self.temp + 0.22 * rng.standard_normal()}
        for key, mean in means.items():
            values[key] = mean + sigmas[key] * rng.standard_normal()
        # Bearing damage: intermittent impacts appear first, the overall level and the heat later.
        if self.fault and self.fault.key == "bearing_wear" and s > 0:
            if rng.random() < 0.05 + 0.35 * s:
                size = 0.15 + 2.2 * s ** 0.7
                values["vib"] += abs(rng.standard_normal()) * size * (0.6 if self.asset.kind == "conveyor" else 1.0)
        ordered = {sn.key: float(values[sn.key]) for sn in self.asset.sensors}
        return {"tick": self.tick, "load": self.load, "values": ordered,
                "truth": {"fault": self.fault.key if self.fault and s > 0 else None, "severity": round(s, 4)}}


class PlantSimulator:
    def __init__(self, seed: int | None = None):
        root = np.random.SeedSequence(seed)
        self.units = {a.id: AssetSimulator(a, np.random.default_rng(child), phase=i * 1.7)
                      for i, (a, child) in enumerate(zip(ASSETS, root.spawn(len(ASSETS))))}
        self.tick = 0

    def step(self) -> dict[str, dict]:
        self.tick += 1
        return {asset_id: unit.step() for asset_id, unit in self.units.items()}

    def inject(self, asset_id: str, fault: str, **kwargs) -> ActiveFault:
        return self.units[asset_id].inject(fault, **kwargs)

    def repair(self, asset_id: str) -> None:
        self.units[asset_id].repair()
