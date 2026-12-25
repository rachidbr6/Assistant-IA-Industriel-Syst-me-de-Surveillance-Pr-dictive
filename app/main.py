"""FastAPI application: REST API, WebSocket stream and the supervision web interface.

    uvicorn app.main:app --port 8000

Configuration (environment or .env): GROQ_API_KEY (optional LLM diagnosis), GROQ_MODEL,
SIM_SEED, SIM_SPEED (ticks per second, 1 tick = 30 s of plant time), AUTO_FAULTS (0/1),
SCENARIO (0/1: replay of a shift with an incident at start-up), ASSISTANT_DB (SQLite file;
in memory by default since the simulation restarts with the application).
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .assets import ASSET_BY_ID, ASSETS, FAULTS
from .engine import Engine
from .store import WORK_ORDER_STATUSES, Store

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
load_dotenv(ROOT / ".env")


def _flag(name: str, default: bool) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


def engine_from_env() -> Engine:
    return Engine(Store(os.getenv("ASSISTANT_DB", ":memory:")), seed=int(os.getenv("SIM_SEED", "2026")),
                  ticks_per_second=float(os.getenv("SIM_SPEED", "1")), auto_faults=_flag("AUTO_FAULTS", True),
                  scenario=_flag("SCENARIO", True), model_cache=ROOT / "models")


class InjectRequest(BaseModel):
    fault: str
    ramp_minutes: float = Field(90, ge=10, le=600, description="plant minutes to reach full severity")


class WorkOrderCreate(BaseModel):
    diagnosis_id: int


class WorkOrderUpdate(BaseModel):
    status: str


class SettingsUpdate(BaseModel):
    auto_faults: bool | None = None
    ticks_per_second: float | None = Field(None, ge=0.25, le=8)
    use_llm: bool | None = None


def create_app(engine: Engine | None = None, run_loop: bool = True) -> FastAPI:
    holder: dict[str, Engine] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        eng = engine or engine_from_env()
        await asyncio.to_thread(eng.start)
        holder["engine"] = eng
        if run_loop:
            eng.launch()
        yield
        await eng.stop()

    app = FastAPI(title="Assistant IA industriel", version=__version__, lifespan=lifespan,
                  description="Surveillance prédictive, diagnostic et ordres de travail (usine simulée).")

    def eng() -> Engine:
        return holder["engine"]

    def asset_or_404(asset_id: str):
        if asset_id not in ASSET_BY_ID:
            raise HTTPException(404, f"Équipement inconnu : {asset_id}")
        return ASSET_BY_ID[asset_id]

    # -- plant & assets --------------------------------------------------------------------------
    @app.get("/health")
    def health():
        return {"status": "ok", "version": __version__, "tick": eng().tick}

    @app.get("/api/plant")
    def plant():
        e = eng()
        with e.lock:
            state = e.plant_state()
        state["catalogue"] = [{"id": a.id, "name": a.name, "kind": a.kind, "area": a.area,
                               "sensors": [{"key": s.key, "label": s.label, "unit": s.unit, "scale": s.scale,
                                            "low": s.low, "high": s.high, "decimals": s.decimals} for s in a.sensors]}
                              for a in ASSETS]
        state["settings"] = e.settings()
        return state

    @app.get("/api/assets/{asset_id}")
    def asset(asset_id: str):
        asset_or_404(asset_id)
        with eng().lock:
            return eng().asset_info(asset_id)

    @app.get("/api/assets/{asset_id}/history")
    def history(asset_id: str, minutes: int = Query(240, ge=10, le=720)):
        asset_or_404(asset_id)
        e = eng()
        with e.lock:
            return e.history(asset_id, ticks=int(minutes * 60 / 30))

    @app.post("/api/assets/{asset_id}/inject")
    def inject(asset_id: str, body: InjectRequest):
        a = asset_or_404(asset_id)
        if body.fault not in a.faults:
            raise HTTPException(422, f"{asset_id} n'a pas de mode de défaillance « {body.fault} »")
        return eng().inject(asset_id, body.fault, body.ramp_minutes)

    @app.post("/api/assets/{asset_id}/repair")
    def repair(asset_id: str):
        asset_or_404(asset_id)
        eng().repair(asset_id)
        return {"asset_id": asset_id, "repaired": True}

    @app.post("/api/assets/{asset_id}/diagnose")
    async def diagnose(asset_id: str):
        asset_or_404(asset_id)
        return await asyncio.to_thread(eng().diagnose, asset_id, "demande")

    # -- diagnoses, alarms, work orders ------------------------------------------------------------
    @app.get("/api/diagnoses")
    def diagnoses(asset_id: str | None = None, limit: int = Query(50, ge=1, le=200)):
        return eng().store.diagnoses(asset_id, limit)

    @app.get("/api/diagnoses/{diag_id}")
    def diagnosis(diag_id: int):
        d = eng().store.diagnosis(diag_id)
        if d is None:
            raise HTTPException(404, "Diagnostic introuvable")
        return d

    @app.get("/api/alarms")
    def alarms(active: bool = False, asset_id: str | None = None, limit: int = Query(200, ge=1, le=1000)):
        return eng().store.alarms(active_only=active, asset_id=asset_id, limit=limit)

    @app.post("/api/alarms/{alarm_id}/ack")
    def ack(alarm_id: int):
        row = eng().store.ack_alarm(alarm_id, eng().now())
        if row is None:
            raise HTTPException(404, "Alarme introuvable")
        return row

    @app.post("/api/alarms/ack-all")
    def ack_all():
        return {"acknowledged": eng().store.ack_all(eng().now())}

    @app.get("/api/work-orders")
    def work_orders():
        return eng().store.work_orders()

    @app.post("/api/work-orders", status_code=201)
    def create_work_order(body: WorkOrderCreate):
        try:
            return eng().create_work_order(body.diagnosis_id)
        except KeyError:
            raise HTTPException(404, "Diagnostic introuvable") from None

    @app.patch("/api/work-orders/{wo_id}")
    def update_work_order(wo_id: int, body: WorkOrderUpdate):
        if body.status not in WORK_ORDER_STATUSES:
            raise HTTPException(422, f"Statut attendu : {', '.join(WORK_ORDER_STATUSES)}")
        if eng().store.work_order(wo_id) is None:
            raise HTTPException(404, "Ordre de travail introuvable")
        return eng().set_work_order_status(wo_id, body.status)

    # -- model & settings ------------------------------------------------------------------------
    @app.get("/api/model")
    def model():
        e = eng()
        bench_path = ROOT / "reports" / "benchmark.json"
        bench = json.loads(bench_path.read_text(encoding="utf-8")) if bench_path.exists() else None
        machines = {}
        for aid, rt in e.runtimes.items():
            machines[aid] = {"name": rt.asset.name, "training": rt.model.training,
                             "threshold": round(rt.model.threshold, 4),
                             "sensors": [s.label for s in rt.asset.sensors],
                             "channels": rt.asset.channels,
                             "faults": [{"key": k, "label": FAULTS[k].label, "signature": FAULTS[k].signature}
                                        for k in rt.asset.faults]}
        return {"machines": machines, "benchmark": bench, "training_seconds": e.training_seconds}

    @app.get("/api/settings")
    def get_settings():
        return eng().settings()

    @app.put("/api/settings")
    def put_settings(body: SettingsUpdate):
        return eng().update_settings(body.auto_faults, body.ticks_per_second, body.use_llm)

    # -- live stream ---------------------------------------------------------------------------------
    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        e = eng()
        q = e.subscribe()
        try:
            with e.lock:
                first = {"type": "tick", **e.plant_state(compact=True)}
            await socket.send_json(first)
            while True:
                await socket.send_json(await q.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            e.unsubscribe(q)

    # -- web interface -----------------------------------------------------------------------------
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
