"""SQLite persistence: alarm journal, diagnoses and maintenance work orders."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS alarms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id    TEXT NOT NULL,
    kind        TEXT NOT NULL,              -- 'ai' (behaviour model) | 'limit' (fixed threshold)
    sensor      TEXT,
    direction   TEXT,
    priority    TEXT NOT NULL,              -- Critique | Élevée | Modérée
    message     TEXT NOT NULL,
    value       REAL,
    raised_at   TEXT NOT NULL,              -- plant time, ISO 8601
    raised_tick INTEGER NOT NULL,
    cleared_at  TEXT,
    acked_at    TEXT
);
CREATE INDEX IF NOT EXISTS alarms_active ON alarms (cleared_at, acked_at);

CREATE TABLE IF NOT EXISTS diagnoses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    trigger     TEXT NOT NULL,              -- 'alarme' | 'demande'
    source      TEXT NOT NULL,              -- 'expert' | 'llm'
    urgency     TEXT NOT NULL,
    payload     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_orders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    number       TEXT NOT NULL UNIQUE,
    asset_id     TEXT NOT NULL,
    diagnosis_id INTEGER REFERENCES diagnoses (id),
    title        TEXT NOT NULL,
    priority     TEXT NOT NULL,
    status       TEXT NOT NULL,             -- À planifier | Planifié | En cours | Clôturé
    created_at   TEXT NOT NULL,
    due_at       TEXT,
    closed_at    TEXT,
    payload      TEXT NOT NULL
);
"""

WORK_ORDER_STATUSES = ("À planifier", "Planifié", "En cours", "Clôturé")


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)

    def reset(self) -> None:
        with self.lock:
            self.db.executescript("DELETE FROM alarms; DELETE FROM work_orders; DELETE FROM diagnoses;"
                                  "DELETE FROM sqlite_sequence;")

    def _all(self, sql: str, params=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def _one(self, sql: str, params=()) -> dict | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def _write(self, sql: str, params=()) -> int:
        with self.lock:
            cur = self.db.execute(sql, params)
            self.db.commit()
            return cur.lastrowid

    # -- alarms ----------------------------------------------------------------------------------
    def raise_alarm(self, asset_id: str, kind: str, priority: str, message: str, at: str, tick: int,
                    sensor: str | None = None, direction: str | None = None, value: float | None = None) -> dict:
        alarm_id = self._write(
            "INSERT INTO alarms (asset_id, kind, sensor, direction, priority, message, value, raised_at, raised_tick)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (asset_id, kind, sensor, direction, priority, message, value, at, tick))
        return self.alarm(alarm_id)

    def clear_alarm(self, asset_id: str, kind: str, sensor: str | None, at: str) -> dict | None:
        row = self._one("SELECT id FROM alarms WHERE asset_id = ? AND kind = ? AND sensor IS ? AND cleared_at IS NULL"
                        " ORDER BY id DESC LIMIT 1", (asset_id, kind, sensor))
        if not row:
            return None
        self._write("UPDATE alarms SET cleared_at = ? WHERE id = ?", (at, row["id"]))
        return self.alarm(row["id"])

    def clear_all(self, asset_id: str, at: str) -> None:
        self._write("UPDATE alarms SET cleared_at = ? WHERE asset_id = ? AND cleared_at IS NULL", (at, asset_id))

    def ack_alarm(self, alarm_id: int, at: str) -> dict | None:
        self._write("UPDATE alarms SET acked_at = ? WHERE id = ? AND acked_at IS NULL", (at, alarm_id))
        return self.alarm(alarm_id)

    def ack_all(self, at: str) -> int:
        with self.lock:
            cur = self.db.execute("UPDATE alarms SET acked_at = ? WHERE acked_at IS NULL", (at,))
            self.db.commit()
            return cur.rowcount

    def alarm(self, alarm_id: int) -> dict | None:
        return self._one("SELECT * FROM alarms WHERE id = ?", (alarm_id,))

    def alarms(self, active_only: bool = False, asset_id: str | None = None, limit: int = 200) -> list[dict]:
        """Alarm journal, newest first. 'Active' = not cleared or not yet acknowledged (ISA-18.2)."""
        where, params = [], []
        if active_only:
            where.append("(cleared_at IS NULL OR acked_at IS NULL)")
        if asset_id:
            where.append("asset_id = ?")
            params.append(asset_id)
        sql = "SELECT * FROM alarms" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
        return self._all(sql, (*params, limit))

    # -- diagnoses -------------------------------------------------------------------------------
    def add_diagnosis(self, asset_id: str, payload: dict, trigger: str) -> dict:
        diag_id = self._write(
            "INSERT INTO diagnoses (asset_id, created_at, trigger, source, urgency, payload) VALUES (?, ?, ?, ?, ?, ?)",
            (asset_id, payload["created_at"], trigger, payload["source"], payload["urgency"],
             json.dumps(payload, ensure_ascii=False)))
        return self.diagnosis(diag_id)

    @staticmethod
    def _diag(row: dict | None) -> dict | None:
        if row is None:
            return None
        payload = json.loads(row.pop("payload"))
        return {**payload, **row}

    def diagnosis(self, diag_id: int) -> dict | None:
        return self._diag(self._one("SELECT * FROM diagnoses WHERE id = ?", (diag_id,)))

    def diagnoses(self, asset_id: str | None = None, limit: int = 50) -> list[dict]:
        if asset_id:
            rows = self._all("SELECT * FROM diagnoses WHERE asset_id = ? ORDER BY id DESC LIMIT ?", (asset_id, limit))
        else:
            rows = self._all("SELECT * FROM diagnoses ORDER BY id DESC LIMIT ?", (limit,))
        return [self._diag(r) for r in rows]

    # -- work orders -----------------------------------------------------------------------------
    def add_work_order(self, asset_id: str, title: str, priority: str, created_at: str, due_at: str | None,
                       payload: dict, diagnosis_id: int | None = None) -> dict:
        year = created_at[:4]
        with self.lock:
            n = self.db.execute("SELECT COUNT(*) FROM work_orders WHERE number LIKE ?", (f"OT-{year}-%",)).fetchone()[0]
        number = f"OT-{year}-{n + 1:04d}"
        wo_id = self._write(
            "INSERT INTO work_orders (number, asset_id, diagnosis_id, title, priority, status, created_at, due_at, payload)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (number, asset_id, diagnosis_id, title, priority, WORK_ORDER_STATUSES[0], created_at, due_at,
             json.dumps(payload, ensure_ascii=False)))
        return self.work_order(wo_id)

    def set_work_order_status(self, wo_id: int, status: str, at: str) -> dict | None:
        if status not in WORK_ORDER_STATUSES:
            raise ValueError(f"Statut inconnu : {status}")
        closed = at if status == "Clôturé" else None
        self._write("UPDATE work_orders SET status = ?, closed_at = ? WHERE id = ?", (status, closed, wo_id))
        return self.work_order(wo_id)

    @staticmethod
    def _wo(row: dict | None) -> dict | None:
        if row is None:
            return None
        payload = json.loads(row.pop("payload"))
        return {**row, **payload}

    def work_order(self, wo_id: int) -> dict | None:
        return self._wo(self._one("SELECT * FROM work_orders WHERE id = ?", (wo_id,)))

    def open_work_order_for(self, asset_id: str) -> dict | None:
        return self._wo(self._one("SELECT * FROM work_orders WHERE asset_id = ? AND status != 'Clôturé'"
                                  " ORDER BY id DESC LIMIT 1", (asset_id,)))

    def work_orders(self, limit: int = 100) -> list[dict]:
        return [self._wo(r) for r in self._all("SELECT * FROM work_orders ORDER BY id DESC LIMIT ?", (limit,))]
