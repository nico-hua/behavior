"""Durable run index with an append-only event stream and portable per-run files."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
from threading import RLock
from uuid import uuid4

from .model_usage import attach_usage


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def write_json(path: Path, value):
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.flush()
        os.fsync(output.fileno())
    temp.replace(path)


class Store:
    """Only the process owning the records directory may recover/dispatch runs."""

    def __init__(self, root, secrets=()):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.secrets = [s for s in secrets if s]
        self.lock = RLock()
        self.owner = (self.root / ".owner").open("a")
        if os.name == "posix":
            import fcntl
            try:
                fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.owner.close()
                raise RuntimeError("Another runtime owns this record store") from None
        self.db = sqlite3.connect(self.root / "behavior.sqlite3", check_same_thread=False)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, scene TEXT, digest TEXT, quarantined INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started_at TEXT, status TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, run_id TEXT, node_id TEXT, status TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, run_id TEXT, task_id TEXT, data TEXT);
            CREATE INDEX IF NOT EXISTS run_events ON events(run_id,seq);
            CREATE TABLE IF NOT EXISTS actions (id TEXT PRIMARY KEY, task_id TEXT, robot_id TEXT, data TEXT);
        """)
        for data, in self.db.execute("SELECT data FROM runs WHERE status IN ('planning','running','cancelling')").fetchall():
            run = json.loads(data)
            run.update(status="interrupted", error="Controller interrupted. No task was replayed.", ended_at=now())
            for row in run["tasks"].values():
                if row["status"] in ("running", "pending"):
                    row["status"] = "unknown" if row["status"] == "running" else "skipped"
            self.save(run)

    def close(self):
        with self.lock:
            self.db.close()
            self.owner.close()

    def clean(self, value, *, model=False):
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[redacted]")
        elif isinstance(value, dict):
            return {k: self.clean(v, model=model) for k, v in value.items()
                    if not model or k.lower() not in ("api_key", "authorization", "reasoning_content", "reasoning")}
        elif isinstance(value, (list, tuple)):
            return [self.clean(v, model=model) for v in value]
        return value

    def directory(self, uid):
        return self.root / "runs" / uid

    def create(self, instruction, plan_only, *, received_ns=None, pair_id=None,
               max_replans=0, max_local_retries=1):
        uid = uuid4().hex
        run = dict(id=uid, instruction=instruction, plan_only=plan_only, session=None, plan=None,
                   status="planning", started_at=now(), ended_at=None, tasks={}, error=None, summary={},
                   model_usage=None, method="A", pair_id=pair_id, previous_tasks=[],
                   timing={"t0_ns": received_ns or time.monotonic_ns(), "t1_ns": None, "t2_ns": None},
                   budget={"max_replans": max_replans, "max_local_retries": max_local_retries},
                   plans=[], recoveries=[], plan_version=None)
        folder = self.directory(uid)
        (folder / "planning").mkdir(parents=True)
        (folder / "tasks").mkdir()
        write_json(folder / "request.json", self.clean(run))
        self.save(run)
        return run

    def record_scene(self, run, scene, snapshot):
        session = snapshot["session"]
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO sessions(id,scene,digest) VALUES(?,?,?)",
                            (session, scene.id, scene.digest))
        run.update(session=session, scene_id=scene.id, digest=scene.digest, seed=snapshot.get("seed"),
                   variant=snapshot.get("variant"), reset_count=snapshot.get("reset_count"))
        folder = self.directory(run["id"])
        write_json(folder / "scene_snapshot.json", self.clean(snapshot))
        write_json(folder / "resolved_config.json", scene.resolved())
        self.save(run)

    def blocked(self, session):
        with self.lock:
            return bool(self.db.execute("SELECT 1 FROM sessions WHERE id=? AND quarantined=1", (session,)).fetchone())

    def clear_block(self, session):
        with self.lock, self.db:
            self.db.execute("UPDATE sessions SET quarantined=0 WHERE id=?", (session,))

    def _refresh_usage(self, payload):
        # Older archives have no model_result events. Keep their usage unknown.
        if "model_usage" not in payload:
            return
        events = self.db.execute(
            "SELECT data FROM events WHERE run_id=? AND json_extract(data, '$.event')='model_result' ORDER BY seq",
            (payload["id"],))
        attach_usage(payload, (json.loads(data) for data, in events))

    def save(self, run, node_id=None):
        uid = run["id"]
        run["summary"] = dict(Counter(row["status"] for row in run["tasks"].values()))
        payload = self.clean(run)
        with self.lock, self.db:
            self._refresh_usage(payload)
            if run["session"] and "unknown" in run["summary"]:
                self.db.execute("INSERT INTO sessions(id,quarantined) VALUES(?,1) "
                                "ON CONFLICT(id) DO UPDATE SET quarantined=1", (run["session"],))
            self.db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?)",
                            (uid, run["started_at"], run["status"], json.dumps(payload, allow_nan=False)))
            for key, row in payload["tasks"].items():
                if node_id and node_id != key:
                    continue
                self.db.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?,?,?)",
                                (row["task_id"], uid, key, row["status"], json.dumps(row)))
                folder = self.directory(uid) / "tasks" / row["task_id"]
                if row["status"] not in ("pending", "running"):
                    folder.mkdir(exist_ok=True)
                    write_json(folder / "result.json", row)
            write_json(self.directory(uid) / "result.json", payload)

    def get(self, uid):
        with self.lock:
            record = self.db.execute("SELECT data FROM runs WHERE id=?", (uid,)).fetchone()
            run = json.loads(record[0]) if record else None
            if run and not run["ended_at"]:
                self._refresh_usage(run)
            return run

    def recent(self, limit, *, details=False):
        columns = "data" if details else "id,started_at,status"
        with self.lock:
            rows = self.db.execute(f"SELECT {columns} FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        if not details:
            return [dict(id=i, started_at=t, status=s) for i, t, s in rows]
        fields = ("id", "started_at", "status", "instruction", "scene_id", "plan_only", "ended_at", "summary")
        runs = (json.loads(data) for data, in rows)
        return [{key: run.get(key) for key in fields} for run in runs]

    def emit(self, uid, event, task_id=None, robot_id=None):
        data = self.clean({**event, "at": now(), "monotonic_ns": time.monotonic_ns(), "run_id": uid, "task_id": task_id, "robot_id": robot_id})
        line = json.dumps(data, ensure_ascii=False, allow_nan=False)
        with self.lock, self.db:
            self.db.execute("INSERT INTO events(run_id,task_id,data) VALUES(?,?,?)", (uid, task_id, line))
            if event.get("action_id"):
                self.db.execute("INSERT OR REPLACE INTO actions VALUES(?,?,?,?)",
                                (event["action_id"], task_id, robot_id, line))
            with (self.directory(uid) / "events.jsonl").open("a", encoding="utf-8") as output:
                output.write(line + "\n")

    def events(self, uid, after, limit):
        with self.lock:
            rows = self.db.execute("SELECT seq,data FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                                   (uid, after, limit))
            return [{**json.loads(data), "seq": seq} for seq, data in rows]
