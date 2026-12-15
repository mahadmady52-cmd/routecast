"""SQLite persistence: saved topologies and a history of every simulation run.

The database lives at data/routecast.db by default (override with ROUTECAST_DB).
Only summaries are stored for runs, not every round, so the file stays small.
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "routecast.db")
RUN_KINDS = ("dijkstra", "dv", "ls", "lab", "experiment", "scaling", "live", "quiz")

SCHEMA = """
CREATE TABLE IF NOT EXISTS topologies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    source      TEXT NOT NULL DEFAULT 'user',
    data        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    label       TEXT NOT NULL DEFAULT '',
    routers     INTEGER,
    links       INTEGER,
    params      TEXT NOT NULL DEFAULT '{}',
    summary     TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_kind ON runs(kind, created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or os.environ.get("ROUTECAST_DB") or DEFAULT_PATH
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        # One shared connection guarded by a lock: Flask serves requests on several threads.
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def _exec(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def _query(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # ------------------------------------------------------------------ topologies
    def save_topology(self, name: str, data: dict, source: str = "user", overwrite: bool = False) -> dict:
        name = (name or "").strip()
        if not 1 <= len(name) <= 80:
            raise ValueError("Topology name must be 1-80 characters")
        if not isinstance(data, dict) or not isinstance(data.get("nodes"), list) or not isinstance(data.get("edges"), list):
            raise ValueError("Topology data needs 'nodes' and 'edges' lists")
        blob, now = json.dumps(data), _now()
        existing = self._query("SELECT id FROM topologies WHERE name = ?", (name,))
        if existing and not overwrite:
            raise ValueError(f"A topology named {name!r} already exists")
        if existing:
            self._exec("UPDATE topologies SET data = ?, source = ?, updated_at = ? WHERE id = ?",
                       (blob, source, now, existing[0]["id"]))
            return self.get_topology(existing[0]["id"])
        cur = self._exec("INSERT INTO topologies (name, source, data, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                         (name, source, blob, now, now))
        return self.get_topology(cur.lastrowid)

    def list_topologies(self) -> list[dict]:
        rows = self._query("SELECT id, name, source, data, created_at, updated_at FROM topologies ORDER BY updated_at DESC")
        for r in rows:
            d = json.loads(r.pop("data"))
            r["routers"], r["links"] = len(d["nodes"]), len(d["edges"])
        return rows

    def get_topology(self, tid: int) -> dict:
        rows = self._query("SELECT * FROM topologies WHERE id = ?", (tid,))
        if not rows:
            raise LookupError(f"No saved topology with id {tid}")
        r = rows[0]
        r["data"] = json.loads(r["data"])
        return r

    def delete_topology(self, tid: int) -> None:
        if self._exec("DELETE FROM topologies WHERE id = ?", (tid,)).rowcount == 0:
            raise LookupError(f"No saved topology with id {tid}")

    # ------------------------------------------------------------------ runs
    def record_run(self, kind: str, params: dict, summary: dict, topology: dict | None = None,
                   label: str = "") -> int:
        if kind not in RUN_KINDS:
            raise ValueError(f"Unknown run kind {kind!r}")
        routers = len(topology["nodes"]) if topology else None
        links = len(topology["edges"]) if topology else None
        cur = self._exec(
            "INSERT INTO runs (kind, label, routers, links, params, summary, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, label[:200], routers, links, json.dumps(params), json.dumps(summary), _now()))
        return cur.lastrowid

    def list_runs(self, kind: str | None = None, limit: int = 100) -> list[dict]:
        limit = max(1, min(int(limit), 1000))
        if kind:
            rows = self._query("SELECT * FROM runs WHERE kind = ? ORDER BY id DESC LIMIT ?", (kind, limit))
        else:
            rows = self._query("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            r["params"], r["summary"] = json.loads(r["params"]), json.loads(r["summary"])
        return rows

    def get_run(self, rid: int) -> dict:
        rows = self._query("SELECT * FROM runs WHERE id = ?", (rid,))
        if not rows:
            raise LookupError(f"No run with id {rid}")
        r = rows[0]
        r["params"], r["summary"] = json.loads(r["params"]), json.loads(r["summary"])
        return r

    def clear_runs(self) -> int:
        return self._exec("DELETE FROM runs").rowcount

    def runs_csv(self, kind: str | None = None) -> str:
        """Flatten run summaries into CSV (nested values are written as JSON)."""
        runs = self.list_runs(kind, limit=1000)
        keys = sorted({k for r in runs for k in r["summary"]})
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "created_at", "kind", "label", "routers", "links", *keys])
        for r in runs:
            vals = [r["summary"].get(k) for k in keys]
            w.writerow([r["id"], r["created_at"], r["kind"], r["label"], r["routers"], r["links"],
                        *[json.dumps(v) if isinstance(v, (dict, list)) else v for v in vals]])
        return buf.getvalue()


def rows_to_csv(rows: list[dict]) -> str:
    """CSV for a list of flat dicts (used for raw experiment data)."""
    if not rows:
        return ""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()
