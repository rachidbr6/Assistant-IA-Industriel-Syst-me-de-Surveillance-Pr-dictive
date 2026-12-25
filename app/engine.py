"""Real-time engine: runs the plant simulation, scores every tick, raises alarms, triggers
diagnoses and pushes updates to the browser over WebSocket.

On start-up the engine replays a few hours of plant history through the *same* pipeline
(simulation → model → alarm logic → diagnosis), so the screens open on a realistic situation:
an incident that was handled earlier in the shift, and a machine that is degrading now.
"""

from __future__ import annotations

import asyncio
import os
import random
import threading
import time
from collections import deque
from datetime import datetime, timedelta

import numpy as np

from .assets import ASSETS, ASSET_BY_ID, FAULTS, Asset
from .detection import AlarmLogic, AssetModel, Evaluation, load_or_fit
from .diagnosis import expert_diagnosis, fr, llm_available, llm_diagnosis, urgency_for
from .simulator import DT_SECONDS, AssetSimulator, PlantSimulator
from .store import Store

SIM_WARMUP = 120
POST_REPAIR_INHIBIT = 90      # ticks (45 min) of alarm suppression while a repaired machine settles (ISA-18.2)
DUE = {"Critique": timedelta(hours=4), "Élevée": timedelta(hours=24), "Modérée": timedelta(days=7),
       "Faible": timedelta(days=30)}
STATUS_ORDER = ("normal", "surveillance", "alarme")


class AssetRuntime:
    def __init__(self, asset: Asset, model: AssetModel, unit: AssetSimulator, history_ticks: int):
        self.asset = asset
        self.model = model
        self.unit = unit
        self.state = model.new_state()
        self.alarms = AlarmLogic(asset)
        self.history: deque[dict] = deque(maxlen=history_ticks)
        self.last: Evaluation | None = None
        self.values: dict[str, float] = {}
        self.score = 0.0
        self.index = 0.0
        # Displayed anomaly index: minimum over the alarm on-delay, so crossing 100 = alarm condition met.
        self.index_window: deque[float] = deque(maxlen=self.alarms.cfg.on_delay)
        self.alarm_raised_tick: int | None = None
        self.followup_done = True
        self.full_severity_since: int | None = None
        self.inhibit_until = 0

    def reset_monitoring(self, tick: int) -> None:
        """After a repair: fresh alarm logic, alarms inhibited while temperatures settle."""
        self.alarms.reset()
        self.state.health_hist.clear()
        self.alarm_raised_tick = None
        self.followup_done = True
        self.inhibit_until = tick + POST_REPAIR_INHIBIT


class Engine:
    def __init__(self, store: Store, seed: int = 2026, history_ticks: int = 1440, prefill_ticks: int = 960,
                 ticks_per_second: float = 1.0, auto_faults: bool = True, scenario: bool = True,
                 model_cache=None):
        self.store = store
        self.seed = seed
        self.history_ticks = history_ticks
        self.prefill_ticks = prefill_ticks
        self.ticks_per_second = ticks_per_second
        self.auto_faults = auto_faults
        self.scenario = scenario
        self.model_cache = model_cache
        self.use_llm = llm_available()
        self.lock = threading.RLock()
        self.subscribers: set[asyncio.Queue] = set()
        self.rng = random.Random(seed)
        self.tick = 0
        self.base_time = datetime.now().replace(second=0, microsecond=0) - timedelta(seconds=prefill_ticks * DT_SECONDS)
        self.next_auto_tick: int | None = None
        self.runtimes: dict[str, AssetRuntime] = {}
        self.training_seconds = 0.0
        self._task: asyncio.Task | None = None

    # -- set-up ------------------------------------------------------------------------------------
    def start(self) -> None:
        t0 = time.perf_counter()
        self.plant = PlantSimulator(self.seed)
        for unit in self.plant.units.values():
            for _ in range(SIM_WARMUP):
                unit.step()
        for asset in ASSETS:
            model = load_or_fit(asset, self.model_cache)
            self.runtimes[asset.id] = AssetRuntime(asset, model, self.plant.units[asset.id], self.history_ticks)
        self.training_seconds = round(time.perf_counter() - t0, 1)
        self.prefill()
        self._schedule_auto()

    def time_at(self, tick: int) -> datetime:
        return self.base_time + timedelta(seconds=tick * DT_SECONDS)

    def now(self) -> str:
        return self.time_at(self.tick).isoformat(timespec="seconds")

    def prefill(self) -> None:
        """Replay plant history quickly: the IsolationForest scores are computed in one batch per machine."""
        n = self.prefill_ticks
        script: dict[int, list[tuple]] = {}
        incident = None
        if self.scenario and n >= 600:
            # Earlier in the shift: filters clogging on the extraction fan, handled by a work order
            # (in progress at tick 300, intervention done at 330). Now: a pump bearing degrading.
            incident = {"asset": "V-401", "start": 90, "in_progress": 300, "repaired": 330}
            script = {
                90: [("inject", "V-401", "filter_clogging", 200)],
                330: [("repair", "V-401")],
                n - 150: [("inject", "P-101", "bearing_wear", 260)],
            }
        records: dict[str, list[tuple]] = {aid: [] for aid in self.runtimes}
        for t in range(n):
            for action in script.get(t, []):
                if action[0] == "inject":
                    self.plant.inject(action[1], action[2], ramp=action[3])
                else:
                    self.plant.repair(action[1])
            step = self.plant.step()
            for aid, rt in self.runtimes.items():
                r = step[aid]
                ev = rt.model.update(rt.state, r["load"], r["values"], raw_score=0.0)
                records[aid].append((r, ev))
        scores = {aid: rt.model.raw_scores(np.array([ev.features for _, ev in records[aid]])) / rt.model.threshold
                  for aid, rt in self.runtimes.items()}

        # Second pass, tick by tick: alarm logic, diagnoses, and the handling of the earlier incident
        # (the supervisor opens a work order, the team intervenes, the machine is back in service).
        raised: int | None = None
        handled_wo: int | None = None
        for t in range(n):
            self.tick = t + 1
            for aid, rt in self.runtimes.items():
                r, ev = records[aid][t]
                self._record(rt, r["values"], ev, float(scores[aid][t]))
            if incident is None:
                continue
            rt = self.runtimes[incident["asset"]]
            if raised is None and rt.alarm_raised_tick is not None:
                raised = rt.alarm_raised_tick
            if raised is not None and handled_wo is None and (self.tick == raised + 24 or self.tick == incident["in_progress"] - 1):
                diag = self.store.diagnoses(incident["asset"], limit=1)
                if diag:
                    handled_wo = self.create_work_order(diag[0]["id"])["id"]
                    self.store.ack_all(self.now())
            if handled_wo and self.tick == incident["in_progress"]:
                self.store.set_work_order_status(handled_wo, "En cours", self.now())
            if handled_wo and self.tick == incident["repaired"] + 1:
                self.close_work_order(handled_wo, replay=True)
            if handled_wo and self.tick == incident["repaired"] + 20:
                self.store.ack_all(self.now())

    # -- per-tick processing -----------------------------------------------------------------------
    def _record(self, rt: AssetRuntime, values: dict, ev: Evaluation, score: float) -> list[dict]:
        rt.last, rt.values, rt.score = ev, values, score
        rt.index_window.append(max(0.0, (score - rt.model.score_ref) / (1 - rt.model.score_ref) * 100))
        rt.index = min(rt.index_window)
        rt.history.append({"t": self.tick, "v": [round(values[s.key], 4) for s in rt.asset.sensors],
                           "e": [round(ev.expected[s.key], 4) for s in rt.asset.sensors],
                           "s": round(rt.index, 1), "h": round(ev.health, 2)})
        events = []
        if not ev.ready or self.tick < rt.inhibit_until:
            return events
        for e in rt.alarms.step(score, values):
            events.extend(self._handle_alarm(rt, e))
        if rt.alarm_raised_tick is not None and not rt.followup_done and self.tick >= rt.alarm_raised_tick + 20:
            rt.followup_done = True
            events.extend(self._followup(rt))
        return events

    def _handle_alarm(self, rt: AssetRuntime, e: dict) -> list[dict]:
        asset, now = rt.asset, self.now()
        if e["type"] == "clear":
            row = self.store.clear_alarm(asset.id, e["kind"], e.get("sensor"), now)
            if e["kind"] == "ai":
                rt.alarm_raised_tick = None
            return [{"type": "alarm", "alarm": row}] if row else []
        if e["kind"] == "limit":
            s = asset.sensor(e["sensor"])
            v = rt.values[s.key]
            limit = s.high if e["direction"] == "high" else s.low
            where = "au-dessus du seuil haut" if e["direction"] == "high" else "sous le seuil bas"
            msg = f"{s.label} {where} : {fr(v, s.decimals)} {s.unit} (seuil {fr(limit, s.decimals)})"
            row = self.store.raise_alarm(asset.id, "limit", "Critique", msg, now, self.tick, s.key, e["direction"], v)
            return [{"type": "alarm", "alarm": row}]
        # Behaviour-model alarm → automatic diagnosis.
        diag = self.diagnose(asset.id, trigger="alarme")
        top = diag["causes"][0]["label"].lower() if diag["causes"] else "cause non caractérisée"
        priority = "Critique" if diag["urgency"] == "Critique" else ("Élevée" if diag["urgency"] == "Élevée" else "Modérée")
        msg = f"Comportement anormal : {top}" + (" probable" if diag["causes"] else "")
        row = self.store.raise_alarm(asset.id, "ai", priority, msg, now, self.tick, value=round(rt.score, 3))
        rt.alarm_raised_tick, rt.followup_done = self.tick, False
        return [{"type": "alarm", "alarm": row}, {"type": "diagnosis", "diagnosis": diag}]

    def _followup(self, rt: AssetRuntime) -> list[dict]:
        """Ten minutes after an alarm the pattern is clearer: re-diagnose and keep it if it changed."""
        previous = self.store.diagnoses(rt.asset.id, limit=1)
        snapshot = self.snapshot(rt.asset.id)
        fresh = expert_diagnosis(rt.asset, snapshot)
        prev_top = previous[0]["causes"][0]["fault"] if previous and previous[0]["causes"] else None
        new_top = fresh["causes"][0]["fault"] if fresh["causes"] else None
        if previous and prev_top == new_top and previous[0]["urgency"] == fresh["urgency"]:
            return []
        return [{"type": "diagnosis", "diagnosis": self._store_diagnosis(rt.asset.id, fresh, "suivi")}]

    def step(self) -> list[dict]:
        with self.lock:
            self.tick += 1
            self._auto_fault()
            step = self.plant.step()
            events: list[dict] = []
            for aid, rt in self.runtimes.items():
                r = step[aid]
                ev = rt.model.update(rt.state, r["load"], r["values"])
                events.extend(self._record(rt, r["values"], ev, ev.score))
                self._safety_net(rt)
            return [{"type": "tick", **self.plant_state(compact=True)}, *events]

    def _safety_net(self, rt: AssetRuntime) -> None:
        """A fault left at full severity for 2 h of plant time is repaired (emergency intervention)."""
        if rt.unit.severity() >= 1.0:
            rt.full_severity_since = rt.full_severity_since or self.tick
            if self.tick - rt.full_severity_since > 240:
                self.repair(rt.asset.id)
                rt.reset_monitoring(self.tick)
                self.store.clear_all(rt.asset.id, self.now())
        else:
            rt.full_severity_since = None

    def _schedule_auto(self) -> None:
        self.next_auto_tick = self.tick + int(self.rng.expovariate(1 / 700)) + 240

    def _auto_fault(self) -> None:
        if not self.auto_faults or self.next_auto_tick is None or self.tick < self.next_auto_tick:
            return
        healthy = [rt for rt in self.runtimes.values()
                   if rt.unit.fault is None and not rt.alarms.ai_active and not self.store.open_work_order_for(rt.asset.id)]
        if healthy and sum(rt.unit.fault is not None for rt in self.runtimes.values()) < 2:
            rt = self.rng.choice(healthy)
            rt.unit.inject(self.rng.choice(rt.asset.faults), ramp=self.rng.randint(180, 360))
        self._schedule_auto()

    # -- views ---------------------------------------------------------------------------------------
    def asset_state(self, rt: AssetRuntime, compact: bool = False) -> dict:
        ev = rt.last
        limit_alarms = [k for k, on in rt.alarms.limit_active.items() if on]
        inhibited = self.tick < rt.inhibit_until
        if rt.alarms.ai_active or limit_alarms:
            status = "alarme"
        elif inhibited or rt.score > 1.0 or (ev and ev.health < 85):
            status = "surveillance"
        else:
            status = "normal"
        wo = None if compact else self.store.open_work_order_for(rt.asset.id)
        out = {
            "id": rt.asset.id, "status": status, "score": round(rt.score, 3), "index": round(rt.index, 1),
            "values": {k: round(v, 4) for k, v in rt.values.items()},
            "expected": {k: round(v, 4) for k, v in (ev.expected if ev else {}).items()},
            "z": {k: round(v, 2) for k, v in (ev.evidence if ev else {}).items()},
            "health": round(ev.health, 1) if ev else 100.0,
            "rul_hours": ev.rul_hours if ev else None, "rul_confidence": ev.rul_confidence if ev else None,
            "ai_alarm": rt.alarms.ai_active, "limit_alarms": limit_alarms,
            "inhibited": inhibited,
        }
        if not compact:
            out["work_order"] = wo
            f = rt.unit.fault
            # Ground truth of the simulation bench: shown in its own panel, never used by the models.
            out["simulation"] = ({"fault": f.key, "label": FAULTS[f.key].label, "severity": round(rt.unit.severity(), 3)}
                                 if f else None)
        return out

    def plant_state(self, compact: bool = False) -> dict:
        active = self.store.alarms(active_only=True)
        return {
            "tick": self.tick, "time": self.now(), "tick_seconds": DT_SECONDS,
            "speed": self.ticks_per_second * DT_SECONDS,
            "assets": {aid: self.asset_state(rt, compact) for aid, rt in self.runtimes.items()},
            "alarm_summary": {
                "active": sum(1 for a in active if a["cleared_at"] is None),
                "unacked": sum(1 for a in active if a["acked_at"] is None),
                "by_priority": {p: sum(1 for a in active if a["priority"] == p and a["cleared_at"] is None)
                                for p in ("Critique", "Élevée", "Modérée")},
            },
        }

    def asset_info(self, asset_id: str) -> dict:
        rt = self.runtimes[asset_id]
        a, m = rt.asset, rt.model
        return {
            "id": a.id, "name": a.name, "kind": a.kind, "area": a.area, "rated": a.rated,
            "sensors": [{"key": s.key, "label": s.label, "unit": s.unit, "scale": s.scale, "low": s.low,
                         "high": s.high, "decimals": s.decimals, "sigma": round(float(m.sigma[i]), 4)}
                        for i, s in enumerate(a.sensors)],
            "channels": a.channels,
            "faults": [{"key": k, "label": FAULTS[k].label, "description": FAULTS[k].description} for k in a.faults],
            "training": m.training,
            "state": self.asset_state(rt),
        }

    def history(self, asset_id: str, ticks: int = 480) -> dict:
        rt = self.runtimes[asset_id]
        points = list(rt.history)[-ticks:]
        return {"sensors": [s.key for s in rt.asset.sensors], "tick_seconds": DT_SECONDS,
                "start_time": self.time_at(points[0]["t"]).isoformat(timespec="seconds") if points else self.now(),
                "t": [p["t"] for p in points], "values": [p["v"] for p in points], "expected": [p["e"] for p in points],
                "index": [p["s"] for p in points], "health": [p["h"] for p in points],
                "alarms": [a for a in self.store.alarms(asset_id=asset_id, limit=50)
                           if a["raised_tick"] >= (points[0]["t"] if points else 0)]}

    def snapshot(self, asset_id: str) -> dict:
        rt = self.runtimes[asset_id]
        ev = rt.last
        return {"values": dict(rt.values), "expected": dict(ev.expected), "z": dict(ev.evidence), "health": ev.health,
                "rul_hours": ev.rul_hours, "rul_confidence": ev.rul_confidence,
                "limit_alarms": [k for k, on in rt.alarms.limit_active.items() if on]}

    # -- actions -------------------------------------------------------------------------------------
    def _store_diagnosis(self, asset_id: str, payload: dict, trigger: str) -> dict:
        payload["created_at"] = self.now()
        return self.store.add_diagnosis(asset_id, payload, trigger)

    def diagnose(self, asset_id: str, trigger: str = "demande") -> dict:
        with self.lock:
            asset = ASSET_BY_ID[asset_id]
            snapshot = self.snapshot(asset_id)
            expert = expert_diagnosis(asset, snapshot)
        payload = llm_diagnosis(asset, snapshot, expert) if self.use_llm and trigger == "demande" else expert
        with self.lock:
            return self._store_diagnosis(asset_id, payload, trigger)

    def inject(self, asset_id: str, fault: str, ramp_minutes: float = 90) -> dict:
        with self.lock:
            rt = self.runtimes[asset_id]
            f = rt.unit.inject(fault, ramp=int(ramp_minutes * 60 / DT_SECONDS))
            return {"asset_id": asset_id, "fault": f.key, "label": FAULTS[f.key].label, "ramp_ticks": f.ramp}

    def repair(self, asset_id: str) -> None:
        with self.lock:
            rt = self.runtimes[asset_id]
            rt.unit.repair()
            rt.full_severity_since = None

    def create_work_order(self, diagnosis_id: int) -> dict:
        with self.lock:
            d = self.store.diagnosis(diagnosis_id)
            if d is None:
                raise KeyError(diagnosis_id)
            existing = self.store.open_work_order_for(d["asset_id"])
            if existing:
                return existing
            asset = ASSET_BY_ID[d["asset_id"]]
            top = d["causes"][0] if d["causes"] else None
            title = f"{asset.id} {asset.name} : {(top['label'] if top else 'Inspection après comportement anormal').lower()}"
            created = self.time_at(self.tick)
            payload = {"fault": top["fault"] if top else None, "summary": d["summary"], "actions": d["actions"],
                       "parts": d["parts"], "duration_h": d["duration_h"], "skill": d["skill"],
                       "window": d["window"]}
            return self.store.add_work_order(asset.id, title, d["urgency"], created.isoformat(timespec="seconds"),
                                             (created + DUE[d["urgency"]]).isoformat(timespec="seconds"), payload,
                                             diagnosis_id)

    def close_work_order(self, wo_id: int, replay: bool = False) -> dict:
        """Closing a work order means the intervention was done: the simulated machine is repaired.

        During the start-up replay the repair is already part of the simulated history.
        """
        with self.lock:
            wo = self.store.set_work_order_status(wo_id, "Clôturé", self.now())
            rt = self.runtimes[wo["asset_id"]]
            if replay:
                rt.alarms.reset()
                rt.alarm_raised_tick, rt.followup_done = None, True
                rt.inhibit_until = self.tick + POST_REPAIR_INHIBIT
            else:
                rt.unit.repair()
                rt.reset_monitoring(self.tick)
            self.store.clear_all(wo["asset_id"], self.now())
            return wo

    def set_work_order_status(self, wo_id: int, status: str) -> dict:
        if status == "Clôturé":
            return self.close_work_order(wo_id)
        with self.lock:
            return self.store.set_work_order_status(wo_id, status, self.now())

    def settings(self) -> dict:
        return {"auto_faults": self.auto_faults, "ticks_per_second": self.ticks_per_second,
                "speed": self.ticks_per_second * DT_SECONDS, "llm_available": llm_available(),
                "use_llm": self.use_llm and llm_available(), "llm_model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
                "training_seconds": self.training_seconds}

    def update_settings(self, auto_faults: bool | None = None, ticks_per_second: float | None = None,
                        use_llm: bool | None = None) -> dict:
        with self.lock:
            if auto_faults is not None:
                self.auto_faults = auto_faults
                self._schedule_auto()
            if ticks_per_second is not None:
                self.ticks_per_second = float(min(max(ticks_per_second, 0.25), 8.0))
            if use_llm is not None:
                self.use_llm = use_llm and llm_available()
        return self.settings()

    # -- async loop & WebSocket fan-out ---------------------------------------------------------------
    async def run(self) -> None:
        while True:
            started = time.perf_counter()
            messages = await asyncio.to_thread(self.step)
            for q in list(self.subscribers):
                for m in messages:
                    if q.qsize() < 200:
                        q.put_nowait(m)
            await asyncio.sleep(max(0.0, 1.0 / self.ticks_per_second - (time.perf_counter() - started)))

    def launch(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)
