"""Helpers shared by the tests: a warmed-up machine and the live monitoring chain."""

from __future__ import annotations

import numpy as np

from app.detection import AlarmLogic, AssetModel
from app.simulator import AssetSimulator

SIM_WARMUP = 120  # the plant runs before monitoring starts, as during training


def new_unit(asset, seed: int) -> AssetSimulator:
    unit = AssetSimulator(asset, np.random.default_rng(seed))
    for _ in range(SIM_WARMUP):
        unit.step()
    return unit


def monitor(model: AssetModel, unit: AssetSimulator, ticks: int, state=None, alarms: AlarmLogic | None = None):
    """Run the monitoring chain; returns (reading, evaluation, alarm events) per tick.

    The IsolationForest scores are computed in one batch, then the alarm logic runs tick by tick:
    the result is identical to the live path (see test_batch_scoring_matches_streaming), only faster.
    """
    state = state or model.new_state()
    alarms = alarms or AlarmLogic(model.asset)
    rows = []
    for _ in range(ticks):
        r = unit.step()
        rows.append((r, model.update(state, r["load"], r["values"], raw_score=0.0)))
    scores = model.raw_scores(np.array([ev.features for _, ev in rows])) / model.threshold
    out = []
    for (r, ev), score in zip(rows, scores):
        ev.score = float(score)
        out.append((r, ev, alarms.step(ev.score, r["values"]) if ev.ready else []))
    return out
