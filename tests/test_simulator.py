import numpy as np
import pytest

from app.assets import ASSET_BY_ID, ASSETS
from app.simulator import AssetSimulator, PlantSimulator

from .helpers import new_unit


def test_same_seed_gives_the_same_plant():
    a, b = PlantSimulator(42), PlantSimulator(42)
    for _ in range(50):
        assert a.step() == b.step()


@pytest.mark.parametrize("asset", ASSETS, ids=lambda a: a.id)
def test_healthy_operation_stays_inside_the_classic_limits(asset):
    unit = new_unit(asset, seed=3)
    rows = [unit.step() for _ in range(2880)]  # 24 h of plant time
    for s in asset.sensors:
        v = np.array([r["values"][s.key] for r in rows])
        if s.high is not None:
            assert v.max() < s.high, s.key
        if s.low is not None:
            assert v.min() > s.low, s.key
    assert all(r["truth"]["fault"] is None for r in rows)


def test_fault_severity_grows_to_one_and_repair_clears_it():
    unit = new_unit(ASSET_BY_ID["P-101"], seed=0)
    unit.inject("bearing_wear", ramp=100)
    severity = [unit.step()["truth"]["severity"] for _ in range(120)]
    assert severity[0] < 0.01
    assert severity == sorted(severity)
    assert severity[99] == pytest.approx(1.0)
    unit.repair()
    assert unit.step()["truth"] == {"fault": None, "severity": 0.0}


def test_a_machine_only_accepts_its_own_fault_modes():
    with pytest.raises(ValueError):
        AssetSimulator(ASSET_BY_ID["M-301"], np.random.default_rng(0)).inject("cavitation")


def test_bearing_wear_shows_impacts_before_heat():
    """The simulated physics the diagnosis relies on: impacts first, temperature later."""
    asset = ASSET_BY_ID["P-101"]
    healthy, faulty = new_unit(asset, seed=5), new_unit(asset, seed=5)
    faulty.inject("bearing_wear", ramp=200)
    h = [healthy.step()["values"] for _ in range(200)]
    f = [faulty.step()["values"] for _ in range(200)]
    early, late = slice(60, 110), slice(150, 200)  # severity ≈ 0.1–0.3, then ≈ 0.5–1

    def spread(rows, key, window):
        return float(np.std(np.diff([r[key] for r in rows[window]])))

    def mean(rows, key, window):
        return float(np.mean([r[key] for r in rows[window]]))

    assert spread(f, "vib", early) > 1.5 * spread(h, "vib", early)
    assert mean(f, "temp", early) - mean(h, "temp", early) < 1.0
    assert mean(f, "temp", late) - mean(h, "temp", late) > 3.0
