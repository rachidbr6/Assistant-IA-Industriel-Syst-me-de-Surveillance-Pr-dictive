"""Benchmark of the monitoring chain on simulated fault scenarios.

For every machine × fault mode, N scenarios with different random seeds: healthy operation, then
a progressive fault. For each scenario it measures whether and when the AI alarm fires, the fault
severity at that moment, how much earlier it fires than the classic threshold alarm, and whether
the diagnosis names the right fault. Long healthy runs give the false-alarm rate.

The parameters of the chain were set on development seeds (``--seed-base 1000``); the published
figures use seeds 0…N-1, which were not used for tuning.

    python scripts/benchmark.py                 # writes reports/benchmark.json
    python scripts/benchmark.py --scenarios 5   # quicker run
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.assets import ASSETS, FAULTS, Asset  # noqa: E402
from app.detection import AlarmLogic, AssetModel  # noqa: E402
from app.diagnosis import expert_diagnosis  # noqa: E402
from app.simulator import DT_SECONDS, AssetSimulator  # noqa: E402

SIM_WARMUP = 120      # the plant runs before monitoring starts (as in training)
WARMUP = 150          # monitored healthy ticks before the fault starts
RAMP = 160            # ticks for the fault to reach full severity (80 min of plant time)
TAIL = 60
DIAG_LATER = 20       # second diagnosis 10 min after the alarm


def run_sequence(model: AssetModel, sim: AssetSimulator, ticks: int, inject_at: int | None = None,
                 fault: str | None = None) -> dict:
    """Simulate, evaluate every tick (streaming path) and score in one batch."""
    for _ in range(SIM_WARMUP):
        sim.step()
    state = model.new_state()
    rows = []
    for t in range(ticks):
        if inject_at is not None and t == inject_at:
            sim.inject(fault, ramp=RAMP)
        r = sim.step()
        ev = model.update(state, r["load"], r["values"], raw_score=0.0)
        rows.append((r, ev))
    scores = model.raw_scores(np.array([ev.features for _, ev in rows])) / model.threshold
    alarms = AlarmLogic(model.asset)
    ai_raises, limit_raises, active_limits = [], [], []
    for i, ((r, ev), score) in enumerate(zip(rows, scores)):
        if not ev.ready:                 # monitoring warm-up: no alarm evaluation
            active_limits.append([])
            continue
        for e in alarms.step(float(score), r["values"]):
            if e["type"] == "raise":
                (ai_raises if e["kind"] == "ai" else limit_raises).append(i)
        active_limits.append([k for k, on in alarms.limit_active.items() if on])
    return {"rows": rows, "scores": scores, "ai": ai_raises, "limit": limit_raises, "limits_on": active_limits}


def diagnose(asset: Asset, run: dict, i: int) -> str | None:
    r, ev = run["rows"][i]
    snapshot = {"values": r["values"], "expected": ev.expected, "z": ev.evidence, "health": ev.health,
                "rul_hours": ev.rul_hours, "rul_confidence": ev.rul_confidence, "limit_alarms": run["limits_on"][i]}
    causes = expert_diagnosis(asset, snapshot)["causes"]
    return causes[0]["fault"] if causes else None


def scenario(model: AssetModel, asset: Asset, fault: str, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    sim = AssetSimulator(asset, rng, phase=float(rng.uniform(0, 2 * np.pi)))
    run = run_sequence(model, sim, WARMUP + RAMP + TAIL, inject_at=WARMUP, fault=fault)
    onset = WARMUP          # first tick with a non-zero severity is WARMUP (+1 step)
    ai_after = [i for i in run["ai"] if i >= onset]
    limit_after = [i for i in run["limit"] if i >= onset]
    out = {"seed": seed, "false_alarms_before": sum(1 for i in run["ai"] if i < onset),
           "detected": bool(ai_after), "limit_alarm": bool(limit_after)}
    if ai_after:
        det = ai_after[0]
        out.update(delay_ticks=det - onset, severity=run["rows"][det][0]["truth"]["severity"],
                   diag=diagnose(asset, run, det),
                   diag_later=diagnose(asset, run, min(det + DIAG_LATER, len(run["rows"]) - 1)))
    if limit_after:
        out["limit_delay_ticks"] = limit_after[0] - onset
    return out


def false_alarm_run(model: AssetModel, asset: Asset, seed: int, days: float) -> dict:
    ticks = int(days * 86400 / DT_SECONDS)
    rng = np.random.default_rng(seed)
    sim = AssetSimulator(asset, rng, phase=float(rng.uniform(0, 2 * np.pi)))
    run = run_sequence(model, sim, ticks)
    flagged = float(np.mean(run["scores"] > 1.0))
    return {"days": days, "ai_alarms": len(run["ai"]), "limit_alarms": len(run["limit"]),
            "ticks_above_threshold": round(flagged, 5)}


def minutes(ticks: float) -> float:
    return round(ticks * DT_SECONDS / 60, 1)


def summarise(results: list[dict], fault: str) -> dict:
    det = [r for r in results if r["detected"]]
    both = [r for r in det if "limit_delay_ticks" in r]
    out = {
        "fault": fault, "label": FAULTS[fault].label, "scenarios": len(results),
        "detected": len(det), "detection_rate": round(len(det) / len(results), 4),
        "false_alarms_before_fault": sum(r["false_alarms_before"] for r in results),
        "limit_alarm_fired": sum(r["limit_alarm"] for r in results),
    }
    if det:
        out.update(
            median_delay_min=minutes(statistics.median(r["delay_ticks"] for r in det)),
            median_severity=round(statistics.median(r["severity"] for r in det), 3),
            diagnosis_at_alarm=round(sum(r["diag"] == fault for r in det) / len(det), 4),
            diagnosis_10min_later=round(sum(r["diag_later"] == fault for r in det) / len(det), 4),
            confusions={k: sum(r["diag"] == k for r in det) for k in {r["diag"] for r in det} if k != fault},
        )
    if both:
        out["median_lead_min"] = minutes(statistics.median(r["limit_delay_ticks"] - r["delay_ticks"] for r in both))
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scenarios", type=int, default=20, help="scenarios per machine × fault")
    p.add_argument("--seed-base", type=int, default=0, help="1000 = development seeds")
    p.add_argument("--healthy-days", type=float, default=14.0, help="healthy operation simulated per machine")
    p.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "benchmark.json"))
    args = p.parse_args(argv)

    t0 = time.perf_counter()
    report = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "protocol": {"scenarios_per_fault": args.scenarios, "seed_base": args.seed_base,
                           "tick_seconds": DT_SECONDS, "healthy_before_fault_min": minutes(WARMUP),
                           "fault_ramp_min": minutes(RAMP), "healthy_days_per_machine": args.healthy_days},
              "machines": {}}
    for k, asset in enumerate(ASSETS):
        model = AssetModel(asset).fit()
        faults = []
        for j, fault in enumerate(asset.faults):
            seeds = [args.seed_base + 100 * k + 10_000 * j + n for n in range(args.scenarios)]
            faults.append(summarise([scenario(model, asset, fault, s) for s in seeds], fault))
        healthy = false_alarm_run(model, asset, args.seed_base + 777 + k, args.healthy_days)
        healthy["ai_alarms_per_day"] = round(healthy["ai_alarms"] / healthy["days"], 3)
        report["machines"][asset.id] = {"name": asset.name, "training": model.training, "faults": faults,
                                        "healthy": healthy}
        print(f"{asset.id}  false alarms {healthy['ai_alarms']} in {healthy['days']:g} days")
        for f in faults:
            print(f"  {f['fault']:16s} detected {f['detected']}/{f['scenarios']}  "
                  f"delay {f.get('median_delay_min')} min  sev {f.get('median_severity')}  "
                  f"diag {f.get('diagnosis_at_alarm')} -> {f.get('diagnosis_10min_later')}  "
                  f"lead {f.get('median_lead_min')} min ({f['limit_alarm_fired']} limit)  {f.get('confusions')}")

    all_f = [f for m in report["machines"].values() for f in m["faults"]]
    n = sum(f["scenarios"] for f in all_f)
    det = sum(f["detected"] for f in all_f)
    weighted = lambda key: round(sum(f.get(key, 0) * f["detected"] for f in all_f) / max(det, 1), 4)  # noqa: E731
    days = sum(m["healthy"]["days"] for m in report["machines"].values())
    leads = [f["median_lead_min"] for f in all_f if "median_lead_min" in f]
    report["overall"] = {
        "scenarios": n, "detection_rate": round(det / n, 4),
        "diagnosis_at_alarm": weighted("diagnosis_at_alarm"),
        "diagnosis_10min_later": weighted("diagnosis_10min_later"),
        "false_alarms_per_machine_day": round(sum(m["healthy"]["ai_alarms"] for m in report["machines"].values()) / days, 3),
        "median_delay_min": statistics.median(f["median_delay_min"] for f in all_f if "median_delay_min" in f),
        "median_lead_min": statistics.median(leads) if leads else None,
        "seconds": round(time.perf_counter() - t0, 1),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print("overall:", report["overall"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
