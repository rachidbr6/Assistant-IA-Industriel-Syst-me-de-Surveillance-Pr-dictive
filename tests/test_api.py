"""End-to-end through the HTTP API. The engine does not tick on its own here (run_loop=False):
the tests advance the plant explicitly, so every run is reproducible."""

import re

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.engine import Engine
from app.main import create_app
from app.store import Store


@pytest.fixture(scope="module")
def engine(models, model_cache):
    # `models` fills the cache first, so the engine only loads the trained models.
    return Engine(Store(), seed=2026, auto_faults=False, model_cache=model_cache)


@pytest.fixture(scope="module")
def client(engine):
    with TestClient(create_app(engine, run_loop=False)) as c:
        yield c


def test_health(client, engine):
    assert client.get("/health").json() == {"status": "ok", "version": __version__, "tick": engine.prefill_ticks}


def test_plant_overview(client):
    p = client.get("/api/plant").json()
    assert set(p["assets"]) == {"P-101", "C-201", "M-301", "V-401"}
    assert [a["id"] for a in p["catalogue"]] == ["P-101", "C-201", "M-301", "V-401"]
    assert p["settings"]["llm_available"] is False


def test_start_up_replays_a_shift_with_a_handled_incident(client):
    orders = client.get("/api/work-orders").json()
    assert [(w["asset_id"], w["status"]) for w in orders] == [("V-401", "Clôturé")]
    alarms = client.get("/api/alarms").json()
    assert {("V-401", "ai"), ("V-401", "limit"), ("P-101", "ai")} <= {(a["asset_id"], a["kind"]) for a in alarms}
    assert client.get("/api/diagnoses", params={"asset_id": "P-101"}).json()[0]["causes"][0]["fault"] == "bearing_wear"
    assert client.get("/api/assets/P-101").json()["state"]["status"] == "alarme"


def test_history_window(client):
    h = client.get("/api/assets/P-101/history", params={"minutes": 60}).json()
    assert len(h["t"]) == len(h["index"]) == len(h["health"]) == 120  # 1 reading every 30 s
    assert len(h["values"][0]) == len(h["expected"][0]) == len(h["sensors"]) == 5


def test_invalid_requests(client):
    assert client.get("/api/assets/X-999").status_code == 404
    assert client.post("/api/assets/M-301/inject", json={"fault": "cavitation"}).status_code == 422
    assert client.post("/api/assets/M-301/inject", json={"fault": "overload", "ramp_minutes": 1}).status_code == 422
    assert client.get("/api/diagnoses/9999").status_code == 404
    assert client.post("/api/alarms/9999/ack").status_code == 404
    assert client.post("/api/work-orders", json={"diagnosis_id": 9999}).status_code == 404


def test_fault_to_alarm_to_diagnosis_to_closed_work_order(client, engine):
    r = client.post("/api/assets/C-201/inject", json={"fault": "air_leak", "ramp_minutes": 40}).json()
    assert (r["fault"], r["ramp_ticks"]) == ("air_leak", 80)

    events = [e for _ in range(140) for e in engine.step()]
    raised = [e["alarm"] for e in events if e["type"] == "alarm" and e["alarm"]["asset_id"] == "C-201"]
    assert raised[0]["kind"] == "ai" and raised[0]["message"].startswith("Comportement anormal")
    automatic = [e["diagnosis"] for e in events if e["type"] == "diagnosis" and e["diagnosis"]["asset_id"] == "C-201"]
    assert automatic[0]["trigger"] == "alarme"

    d = client.post("/api/assets/C-201/diagnose").json()
    assert d["trigger"] == "demande" and d["causes"][0]["fault"] == "air_leak"

    created = client.post("/api/work-orders", json={"diagnosis_id": d["id"]})
    assert created.status_code == 201
    wo = created.json()
    assert re.fullmatch(r"OT-\d{4}-\d{4}", wo["number"]) and wo["status"] == "À planifier"
    assert wo["title"] == "C-201 Compresseur d'air à vis : fuite sur le réseau d'air"
    assert client.post("/api/work-orders", json={"diagnosis_id": d["id"]}).json()["id"] == wo["id"]  # one open WO

    ack = client.post(f"/api/alarms/{raised[0]['id']}/ack").json()
    assert ack["acked_at"] is not None

    assert client.patch(f"/api/work-orders/{wo['id']}", json={"status": "Annulé"}).status_code == 422
    assert client.patch(f"/api/work-orders/{wo['id']}", json={"status": "En cours"}).json()["status"] == "En cours"
    closed = client.patch(f"/api/work-orders/{wo['id']}", json={"status": "Clôturé"}).json()
    assert closed["closed_at"] is not None
    # Closing the work order means the intervention is done: machine repaired, its alarms cleared.
    state = client.get("/api/assets/C-201").json()["state"]
    assert state["simulation"] is None and state["inhibited"] is True
    assert all(a["cleared_at"] for a in client.get("/api/alarms", params={"asset_id": "C-201"}).json())


def test_settings(client):
    s = client.put("/api/settings", json={"ticks_per_second": 2, "auto_faults": False}).json()
    assert s["speed"] == 60 and s["auto_faults"] is False
    assert client.put("/api/settings", json={"ticks_per_second": 50}).status_code == 422
    assert client.put("/api/settings", json={"use_llm": True}).json()["use_llm"] is False  # no key


def test_model_page_data(client):
    m = client.get("/api/model").json()
    assert set(m["machines"]) == {"P-101", "C-201", "M-301", "V-401"}
    assert m["benchmark"]["overall"]["scenarios"] == 240


def test_live_stream_and_web_interface(client):
    with client.websocket_connect("/ws") as ws:
        first = ws.receive_json()
    assert first["type"] == "tick" and set(first["assets"]) == {"P-101", "C-201", "M-301", "V-401"}
    page = client.get("/")
    assert page.status_code == 200 and "Assistant IA industriel" in page.text
    assert client.get("/static/js/app.js").status_code == 200
