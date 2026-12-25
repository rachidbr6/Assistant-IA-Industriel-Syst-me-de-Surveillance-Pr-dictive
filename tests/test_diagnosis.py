import json
import sys
import types

import pytest

from app.assets import ASSET_BY_ID, ASSETS
from app.detection import AlarmLogic
from app.diagnosis import (EXPERT_ENGINE, duration_text, expert_diagnosis, fr, llm_available, llm_diagnosis,
                           urgency_for)

from .helpers import monitor, new_unit


def test_french_number_format():
    assert fr(1234.5) == "1\u202f234,5"
    assert fr(-0.25, 2) == "-0,25"
    assert fr(7, 0) == "7"


def test_remaining_time_in_words():
    assert duration_text(0.5) == "30 min"
    assert duration_text(0.001) == "1 min"
    assert duration_text(2.5) == "2,5 h"


@pytest.mark.parametrize("health, limit, rul, conf, expected", [
    (90, True, None, None, "Critique"),       # a classic threshold is already crossed
    (30, False, None, None, "Critique"),
    (80, False, 3.0, "moyenne", "Critique"),  # trend: critical level within 4 h
    (80, False, 3.0, "faible", "Modérée"),    # an unreliable trend does not escalate on its own
    (55, False, None, None, "Élevée"),
    (90, False, 12.0, "haute", "Élevée"),
    (75, False, None, None, "Modérée"),
    (95, False, None, None, "Faible"),
])
def test_urgency_rules(health, limit, rul, conf, expected):
    assert urgency_for(health, limit, rul, conf) == expected


def snapshot_during_fault(model, asset, fault, seed, after_full=20):
    """Monitor a machine through a fault ramp and return the diagnosis input, as the engine builds it."""
    unit = new_unit(asset, seed)
    state, alarms = model.new_state(), AlarmLogic(asset)
    monitor(model, unit, 150, state, alarms)
    unit.inject(fault, ramp=160)
    r, ev, _ = monitor(model, unit, 160 + after_full, state, alarms)[-1]
    return {"values": r["values"], "expected": ev.expected, "z": ev.evidence, "health": ev.health,
            "rul_hours": ev.rul_hours, "rul_confidence": ev.rul_confidence,
            "limit_alarms": [k for k, on in alarms.limit_active.items() if on]}


CASES = [(a.id, f) for a in ASSETS for f in a.faults]


@pytest.mark.parametrize("asset_id, fault", CASES)
def test_expert_engine_names_the_simulated_fault(models, asset_id, fault):
    asset = ASSET_BY_ID[asset_id]
    d = expert_diagnosis(asset, snapshot_during_fault(models[asset_id], asset, fault, seed=4))
    assert d["causes"] and d["causes"][0]["fault"] == fault
    assert d["engine"] == EXPERT_ENGINE
    assert d["urgency"] in ("Critique", "Élevée")  # full severity
    assert d["actions"] and d["parts"]


def test_without_key_the_llm_agent_returns_the_expert_diagnosis(models):
    asset = ASSET_BY_ID["P-101"]
    snap = snapshot_during_fault(models["P-101"], asset, "cavitation", seed=2)
    assert not llm_available()
    d = llm_diagnosis(asset, snap)
    assert d["source"] == "expert" and "GROQ_API_KEY" in d["fallback"]


class FakeGroq:
    """Stands in for the Groq SDK: returns a canned JSON answer, or fails."""
    answer: str | Exception = ""

    def __init__(self, api_key, timeout):
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        assert kwargs["response_format"] == {"type": "json_object"}
        assert "Contexte de surveillance" in kwargs["messages"][1]["content"]
        if isinstance(FakeGroq.answer, Exception):
            raise FakeGroq.answer
        message = types.SimpleNamespace(content=FakeGroq.answer)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


@pytest.fixture
def fake_groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "groq", types.SimpleNamespace(Groq=FakeGroq))
    return FakeGroq


def test_llm_answer_is_mapped_onto_the_diagnosis_schema(models, fake_groq):
    asset = ASSET_BY_ID["V-401"]
    snap = snapshot_during_fault(models["V-401"], asset, "filter_clogging", seed=2)
    fake_groq.answer = json.dumps({
        "etat": "Filtres colmatés sur V-401", "urgence": "Élevée", "resume": "Le débit d'air chute.",
        "causes": [{"defaut": "Colmatage des filtres", "confiance": 1.4, "indices": ["Débit d'air bas"]}],
        "actions": ["Remplacer les filtres"], "pieces": ["Jeu de filtres"], "duree_h": 1.5,
    }, ensure_ascii=False)
    d = llm_diagnosis(asset, snap)
    assert d["source"] == "llm" and d["urgency"] == "Élevée"
    assert d["causes"][0]["fault"] == "filter_clogging"
    assert d["causes"][0]["confidence"] == 1.0  # clamped
    assert d["actions"] == ["Remplacer les filtres"] and d["duration_h"] == 1.5


def test_llm_failure_falls_back_to_the_expert_engine(models, fake_groq):
    asset = ASSET_BY_ID["V-401"]
    snap = snapshot_during_fault(models["V-401"], asset, "filter_clogging", seed=2)
    fake_groq.answer = TimeoutError("network")
    d = llm_diagnosis(asset, snap)
    assert d["source"] == "expert" and "TimeoutError" in d["fallback"]
    fake_groq.answer = "not json"
    assert llm_diagnosis(asset, snap)["source"] == "expert"
