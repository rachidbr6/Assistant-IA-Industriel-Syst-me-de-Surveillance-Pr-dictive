import pytest

from app.store import Store

T0, T1, T2 = "2026-03-02T08:00:00", "2026-03-02T08:05:00", "2026-03-02T08:30:00"


@pytest.fixture
def store():
    return Store(":memory:")


def test_alarm_lifecycle(store):
    a = store.raise_alarm("P-101", "ai", "Élevée", "Comportement anormal", T0, 10, value=1.3)
    b = store.raise_alarm("P-101", "limit", "Critique", "Vibration au-dessus du seuil haut", T0, 12, "vib", "high", 7.4)
    assert {x["id"] for x in store.alarms(active_only=True)} == {a["id"], b["id"]}

    assert store.ack_alarm(a["id"], T1)["acked_at"] == T1
    cleared = store.clear_alarm("P-101", "limit", "vib", T2)
    assert cleared["id"] == b["id"] and cleared["cleared_at"] == T2
    # Still listed while unacknowledged (ISA-18.2: a cleared alarm waits for acknowledgement).
    assert {x["id"] for x in store.alarms(active_only=True)} == {a["id"], b["id"]}
    assert store.ack_all(T2) == 1
    assert [x["id"] for x in store.alarms(active_only=True)] == [a["id"]]
    assert store.ack_alarm(999, T2) is None


def test_diagnosis_payload_roundtrip(store):
    payload = {"source": "expert", "urgency": "Modérée", "causes": [{"fault": "cavitation", "confidence": 0.8}],
               "summary": "Pression d'aspiration insuffisante.", "created_at": T0}
    d = store.add_diagnosis("P-101", payload, "alarme")
    assert store.diagnosis(d["id"])["causes"][0]["fault"] == "cavitation"
    assert [x["id"] for x in store.diagnoses("P-101")] == [d["id"]]
    assert store.diagnoses("C-201") == []


def test_work_orders_are_numbered_per_year_and_follow_a_status_flow(store):
    first = store.add_work_order("V-401", "Colmatage des filtres sur V-401", "Élevée", T0, T2, {"parts": ["Filtres"]})
    second = store.add_work_order("P-101", "Usure de roulement sur P-101", "Critique", T1, None, {})
    assert (first["number"], second["number"]) == ("OT-2026-0001", "OT-2026-0002")
    assert first["status"] == "À planifier" and first["parts"] == ["Filtres"]

    assert store.open_work_order_for("V-401")["id"] == first["id"]
    store.set_work_order_status(first["id"], "En cours", T1)
    closed = store.set_work_order_status(first["id"], "Clôturé", T2)
    assert closed["closed_at"] == T2
    assert store.open_work_order_for("V-401") is None
    with pytest.raises(ValueError):
        store.set_work_order_status(first["id"], "Annulé", T2)


def test_file_database_persists(tmp_path):
    path = tmp_path / "data" / "assistant.db"
    Store(path).raise_alarm("M-301", "ai", "Modérée", "Comportement anormal", T0, 1)
    assert len(Store(path).alarms()) == 1
