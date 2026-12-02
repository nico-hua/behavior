"""Task execution, persistent state and per-task archives for the Stretch Agent."""
import contextlib
import inspect
import json
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone

from agent.archive import MessageArchive, _sync_directory


MAX_TASK_BODY = 32 * 1024
_ACTIVE = "status IN ('queued','running','cancelling')"
_TERMINAL = {"succeeded", "incomplete", "failed", "cancelled"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _text(value, secret, limit=4096):
    text = str(value)
    if secret:
        text = text.replace(secret, "[redacted]")
    text = re.sub(r"data:image/[^\s,]+,[A-Za-z0-9+/=]+", "[image]", text)
    return text[:limit]


def _clean_event(event, secret):
    """Keep selected telemetry in SQLite; the message archive holds camera files."""
    record = {"at": _now()}
    for k in ("event", "step", "tool", "status", "action_id", "session", "error"):
        value = event.get(k)
        if isinstance(value, (str, int)):
            record[k] = _text(value, secret) if isinstance(value, str) else value
    for k in ("head", "wrist"):
        cam = event.get(k)
        if isinstance(cam, dict):
            record[k] = {field: (v if isinstance(v, int) else _text(v, secret, 128))
                         for field in ("sample_id", "captured_at")
                         if isinstance(v := cam.get(field), (str, int))}
    errors = event.get("errors")
    if isinstance(errors, dict):
        record["errors"] = {k: _text(errors[k], secret, 512) for k in ("head", "wrist", "session") if k in errors}
    if isinstance(event.get("arguments"), dict):
        args = {}
        for k in ("pan_deg", "tilt_deg", "distance_m", "angle_deg", "target", "object", "object_id", "camera"):
            v = event["arguments"].get(k)
            if isinstance(v, str):
                args[k] = _text(v, secret, 256)
            elif isinstance(v, (int, float)):
                args[k] = v
            elif isinstance(v, list) and len(v) <= 3 and all(isinstance(n, (int, float)) for n in v):
                args[k] = v
        record["arguments"] = args
    return record


def _write_record(path, data):
    """Publish complete JSON atomically so readers never observe a partial task."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + "-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        _sync_directory(path.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _lock_directory(path):
    """One owner per run directory even if operators choose different HTTP ports."""
    handle = (path / ".task-worker.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError("Another agent owns the task directory") from exc
    return handle


class Tasks:
    def __init__(self, config, runner, factory):
        self.config, self.runner, self.factory = config, runner, factory
        self.lock = threading.Lock()
        self.worker = None
        self.cancel_event = None
        self.closing = False
        config.runs_dir.mkdir(parents=True, exist_ok=True)
        self.file_lock = _lock_directory(config.runs_dir)
        try:
            self.db = sqlite3.connect(config.runs_dir / "tasks.sqlite3", check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            with self.db:
                self.db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, task TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                    started_at TEXT, ended_at TEXT, answer TEXT, error TEXT)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL, data TEXT NOT NULL)""")
                self.db.execute("CREATE INDEX IF NOT EXISTS events_task ON events(task_id,seq)")
                self.db.execute("CREATE TABLE IF NOT EXISTS pending_results (task_id TEXT PRIMARY KEY)")
                interrupted = {r["id"] for r in self.db.execute("SELECT id FROM tasks WHERE " + _ACTIVE)}
                self.db.execute("UPDATE tasks SET status='incomplete',ended_at=?,error=? WHERE "+_ACTIVE,
                                (_now(), "Agent restarted before a final result. Check the robot before retrying."))
                pending = {r["task_id"] for r in self.db.execute("SELECT task_id FROM pending_results")}
                self._backfill(interrupted | pending)
        except Exception:
            if hasattr(self, "db"):
                self.db.close()
            self.file_lock.close()
            raise

    def _active(self):
        row = self.db.execute("SELECT id FROM tasks WHERE "+_ACTIVE+" LIMIT 1").fetchone()
        return row["id"] if row else None

    def health(self):
        with self.lock:
            active = self._active()
            return {"ok": True, "configured": self.config.configured, "model": self.config.model,
                    "busy": active is not None, "active_task_id": active}

    def get(self, uid):
        with self.lock:
            return self._snapshot(self._row(uid))

    def _row(self, uid):
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (uid,)).fetchone()
        if row is None:
            raise Problem(404, "Unknown task ID")
        return row

    def cancel(self, uid):
        with self.lock:
            row = self._row(uid)
            if row["status"] in ("cancelled", "cancelling"):
                return self._snapshot(row)
            if row["status"] not in ("queued", "running"):
                raise Problem(409, f"Task already ended with status {row['status']}")
            with self.db:
                self.db.execute("UPDATE tasks SET status='cancelling' WHERE id=?", (uid,))
                event = {"event": "cancel_requested", "at": _now()}
                self.db.execute("INSERT INTO events(task_id,data) VALUES(?,?)", (uid, json.dumps(event)))
            self.cancel_event.set()
            return self._snapshot(self._row(uid))

    def _snapshot(self, row):
        uid = row["id"]
        events = self.db.execute("SELECT data FROM events WHERE task_id=? ORDER BY seq", (uid,))
        log = f"{uid}/messages.jsonl"
        return {**dict(row), "steps": [json.loads(e["data"]) for e in events],
                "message_log": log if (self.config.runs_dir / log).is_file() else None}

    def _backfill(self, refresh):
        # Build snapshots from the durable index one task at a time. A restart never
        # fabricates missing messages or images and never re-dispatches robot actions.
        for row in self.db.execute("SELECT * FROM tasks"):
            uid = row["id"]
            if not re.fullmatch(r"[0-9a-f]{32}", uid):
                raise ValueError("Invalid task ID in the task index")
            directory = self.config.runs_dir / uid
            if directory.is_symlink():
                raise OSError(f"Unexpected symbolic link at task directory {directory}")
            directory.mkdir(mode=0o700, exist_ok=True)
            task_path = directory / "task.json"
            result_path = directory / "result.json"
            if not task_path.is_file():
                _write_record(task_path, {key: row[key] for key in ("id", "task", "created_at")})
            if uid in refresh or not result_path.is_file():
                _write_record(result_path, self._snapshot(row))
                self.db.execute("DELETE FROM pending_results WHERE task_id=?", (uid,))

    def _finish(self, uid, status, answer, error):
        """Called under self.lock; SQLite remains the authority after interrupted writes."""
        ended = _now()
        with self.db:
            self.db.execute("UPDATE tasks SET status=?,ended_at=?,answer=?,error=? WHERE id=?",
                            (status, ended, answer, error, uid))
            self.db.execute("INSERT OR IGNORE INTO pending_results(task_id) VALUES(?)", (uid,))
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (uid,)).fetchone()
        path = self.config.runs_dir / uid / "result.json"
        snapshot = self._snapshot(row)
        try:
            _write_record(path, snapshot)
        except OSError:
            # Do not retry a completed physical action to repair its archive.
            detail = f"Could not save result.json after task status {status}. Check the run directory and disk space."
            if error:
                detail += " " + error
            with self.db:
                self.db.execute("UPDATE tasks SET status='failed',error=? WHERE id=?", (detail, uid))
            if path.is_file():
                # A directory sync can fail after rename. Replace that visible snapshot
                # with the error state; pending_results also repairs it on restart.
                snapshot.update(status="failed", error=detail)
                with contextlib.suppress(OSError):
                    _write_record(path, snapshot)
        else:
            with self.db:
                self.db.execute("DELETE FROM pending_results WHERE task_id=?", (uid,))

    def submit(self, instruction):
        with self.lock:
            if self.closing:
                raise Problem(503, "Agent is stopping")
            if not self.config.configured:
                raise Problem(503, "Configure VLM_BASE_URL, VLM_MODEL and VLM_API_KEY in .env")
            if self._active():
                raise Problem(409, "Another task is active")
            uid = uuid.uuid4().hex
            created = _now()
            task = _text(instruction, self.config.api_key, MAX_TASK_BODY)
            archive = None
            try:
                with self.db:
                    self.db.execute("INSERT INTO tasks(id,task,status,created_at) VALUES(?,?,?,?)",
                                    (uid, task, "queued", created))
                    archive = MessageArchive(self.config.runs_dir / uid, self.config.api_key)
                    _write_record(archive.directory / "task.json", {"id": uid, "task": task, "created_at": created})
            except (OSError, sqlite3.Error) as exc:
                if archive is not None:
                    # The exclusive directory belongs to this unaccepted submission.
                    with contextlib.suppress(OSError):
                        (archive.directory / "task.json").unlink(missing_ok=True)
                        archive.log.unlink()
                        archive.images.rmdir()
                        archive.directory.rmdir()
                raise Problem(503, "Cannot create task archive. Check the run directory and available disk space.") from exc
            self.cancel_event = threading.Event()
            worker = threading.Thread(target=self._run, args=(uid, instruction, archive, self.cancel_event),
                                      name="stretch-agent-task", daemon=True)
            try:
                worker.start()
            except RuntimeError:
                self._finish(uid, "failed", None, "Could not start worker")
                raise Problem(503, "Could not start worker")
            self.worker = worker
            return {"id": uid, "status": "queued", "created_at": created,
                    "message_log": f"{uid}/messages.jsonl"}

    def _run(self, uid, instruction, archive, cancel_event):
        def emit(event):
            record = _clean_event(event, self.config.api_key)
            with self.lock, self.db:
                self.db.execute("INSERT INTO events(task_id,data) VALUES(?,?)",
                                (uid, json.dumps(record, ensure_ascii=False, allow_nan=False)))

        with self.lock:
            if cancel_event.is_set():
                self._finish(uid, "cancelled", "任务已取消。", None)
                return
            with self.db:
                self.db.execute("UPDATE tasks SET status='running',started_at=? WHERE id=?", (_now(), uid))
        try:
            runner = self.runner
            factory = self.factory
            if runner is None:
                from agent.loop import run_task as runner
            if factory is None:
                from agent.robot_client import RobotClient as factory
            robot = factory(self.config.robot_url)
            if hasattr(robot, "set_cancel_event"):
                robot.set_cancel_event(cancel_event)
            if hasattr(robot, "set_action_recorder"):
                from agent.robot_trace import ActionRecorder
                robot.set_action_recorder(ActionRecorder(self.config.runs_dir / uid))
            args = (self.config, robot, instruction, emit)
            kwargs = {"archive": archive}
            if self.runner is not None:
                # Decide before execution so an error inside a runner can never replay an action.
                try:
                    inspect.signature(runner).bind(*args, **kwargs)
                except (ValueError, TypeError):
                    kwargs = {}
            result = runner(*args, **kwargs)
            status = result["status"]
            if status not in _TERMINAL:
                raise ValueError("Invalid terminal status")
            answer = _text(result.get("answer", ""), self.config.api_key)
            error = _text(result["error"], self.config.api_key) if result.get("error") else None
        except Exception as exc:
            status, answer = "failed", ""
            error = _text(f"{type(exc).__name__}: {exc}", self.config.api_key)
        with self.lock:
            # Linearize cancellation with normal completion under the same lock.
            # An uncertain physical outcome or missing archive must stay visible.
            if cancel_event.is_set() and error not in {"unknown_action_result", "message_archive_write_failed"}:
                status, answer, error = "cancelled", "任务已取消。", None
            self._finish(uid, status, answer, error)

    def close(self):
        with self.lock:
            self.closing = True
            worker = self.worker
        if worker:
            worker.join()
        self.db.close()
        self.file_lock.close()
