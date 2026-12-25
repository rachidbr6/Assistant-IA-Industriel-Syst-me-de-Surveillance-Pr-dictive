import numpy as np
import pytest

from app.assets import ASSET_BY_ID, ASSETS
from app.detection import AlarmConfig, AlarmLogic, fingerprint, fluct_stat, load_or_fit

from .helpers import monitor, new_unit


def test_fluctuation_ignores_slow_trends():
    ramp = np.arange(10, dtype=float)[:, None] * 0.5
    assert fluct_stat(ramp)[0] == pytest.approx(0.0, abs=1e-12)
    noise = np.random.default_rng(0).normal(0.0, 2.0, size=(5000, 1))
    assert fluct_stat(noise)[0] == pytest.approx(2.0, rel=0.05)


def test_batch_scoring_matches_streaming(models):
    asset, model = ASSET_BY_ID["M-301"], models["M-301"]
    unit, state = new_unit(asset, seed=8), model.new_state()
    live = [model.update(state, r["load"], r["values"]) for r in (unit.step() for _ in range(60))]
    batch = model.raw_scores(np.array([ev.features for ev in live])) / model.threshold
    assert np.allclose(batch, [ev.score for ev in live])


@pytest.mark.parametrize("asset", ASSETS, ids=lambda a: a.id)
def test_healthy_machine_keeps_its_health_and_stays_quiet(models, asset):
    rows = monitor(models[asset.id], new_unit(asset, seed=11), ticks=1440)  # 12 h of plant time
    raised = [e for _, _, events in rows for e in events if e["type"] == "raise"]
    # The false-alarm rate itself (about 1 per 56 machine-days) is measured by scripts/benchmark.py.
    # Here: never a threshold alarm, and the behaviour-model alarm stays exceptional.
    assert not [e for e in raised if e["kind"] == "limit"]
    assert len([e for e in raised if e["kind"] == "ai"]) <= 1
    assert min(ev.health for _, ev, _ in rows[120:]) > 85


@pytest.mark.parametrize("asset_id, fault", [("P-101", "bearing_wear"), ("C-201", "air_leak"),
                                             ("M-301", "belt_slip"), ("V-401", "filter_clogging")])
def test_progressive_fault_is_flagged_before_the_classic_threshold(models, asset_id, fault):
    asset = ASSET_BY_ID[asset_id]
    unit = new_unit(asset, seed=21)
    model = models[asset_id]
    state = model.new_state()
    alarms = AlarmLogic(asset)
    monitor(model, unit, 150, state, alarms)
    unit.inject(fault, ramp=160)
    rows = monitor(model, unit, 220, state, alarms)

    def first(kind):
        return next((i for i, (_, _, events) in enumerate(rows) for e in events
                     if e["type"] == "raise" and e["kind"] == kind), None)

    ai, limit = first("ai"), first("limit")
    assert ai is not None
    assert limit is None or ai < limit
    assert rows[ai][0]["truth"]["severity"] < 0.5
    assert rows[-1][1].health < rows[0][1].health


def test_alarm_needs_five_readings_above_threshold_and_clears_with_hysteresis():
    asset = ASSET_BY_ID["P-101"]
    values = {s.key: (s.low or 0) + 0.5 * ((s.high or s.scale[1]) - (s.low or 0)) for s in asset.sensors}
    logic = AlarmLogic(asset, AlarmConfig(on_delay=5, off_delay=12, reset_level=0.8))
    assert all(not logic.step(1.2, values) for _ in range(4))
    assert logic.step(1.2, values) == [{"type": "raise", "kind": "ai"}]
    assert all(not logic.step(0.9, values) for _ in range(50))  # between reset level and threshold
    assert all(not logic.step(0.5, values) for _ in range(11))
    assert logic.step(0.5, values) == [{"type": "clear", "kind": "ai"}]


def test_limit_alarm_has_an_on_delay_and_a_deadband():
    asset = ASSET_BY_ID["P-101"]
    s = asset.sensor("vib")
    ok = {x.key: (x.low or 0) + 0.5 * ((x.high or x.scale[1]) - (x.low or 0)) for x in asset.sensors}
    high = {**ok, "vib": s.high + 0.5}
    just_below = {**ok, "vib": s.high - 0.001}
    logic = AlarmLogic(asset)
    assert logic.step(0.0, high) == []
    assert logic.step(0.0, high) == [{"type": "raise", "kind": "limit", "sensor": "vib", "direction": "high"}]
    assert all(not logic.step(0.0, just_below) for _ in range(20))  # inside the deadband: still active
    events = [e for _ in range(5) for e in logic.step(0.0, ok)]
    assert events == [{"type": "clear", "kind": "limit", "sensor": "vib"}]


def test_trained_models_are_cached_by_code_fingerprint(models, model_cache):
    asset = ASSET_BY_ID["C-201"]
    files = list(model_cache.glob("C-201-*.joblib"))
    assert [f.name for f in files] == [f"C-201-{fingerprint(asset)}.joblib"]
    again = load_or_fit(asset, model_cache)
    assert again.threshold == models["C-201"].threshold
