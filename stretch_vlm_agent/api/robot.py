"""Loopback HTTP skill and scene-reset submissions, executed on the simulator main thread."""

import copy
import os
import socket
import time
import json
import math
import re
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

from api.agent_socket import AGENT_SOCKET
from robot.base_motion import BASE_MOTIONS, base_motion_target
from robot.executor import look_target


_CAMERA_PATHS = {"/cameras/head": "head", "/cameras/wrist": "wrist"}
_OBSERVATION_PATHS = {"/scene/objects", "/robot/pose", *_CAMERA_PATHS}
_MAX_BODY = 8192
_MAX_HISTORY = 128
_OBJECT_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_ACTION_PATH = re.compile(r"/actions/([0-9a-f]{32})")
_SKILL_TERMINALS = {
    "SKILL_SUCCEEDED": "succeeded", "SKILL_FAILED": "failed", "SKILL_TIMEOUT": "timed_out",
    "SKILL_CANCELLED": "cancelled",
}


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_copy(value):
    return json.loads(json.dumps(value, allow_nan=False))


class _Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON fields are not allowed")
        result[key] = value
    return result


def _object(value):
    if not isinstance(value, str) or not _OBJECT_ID.fullmatch(value) or ".." in value:
        raise ValueError("Expected a scene object identifier")
    return value


def _target(value):
    if not isinstance(value, list):
        return _object(value)
    if len(value) not in (2, 3) or any(type(x) not in (int, float) for x in value):
        raise ValueError("A navigation point needs two or three finite numbers")
    try:
        values = [float(x) for x in value]
    except OverflowError as exc:
        raise ValueError("Navigation coordinates must be finite") from exc
    if not all(math.isfinite(x) for x in values):
        raise ValueError("Navigation coordinates must be finite")
    return values


def _request(value):
    if not isinstance(value, dict):
        raise ValueError("Submit exactly one skill object")
    skill, keys = value.get("skill"), set(value)
    if isinstance(skill, str) and skill in BASE_MOTIONS:
        return {"skill": skill, **base_motion_target(value)}
    if skill == "look":
        return {"skill": skill, **look_target(value)}
    if skill == "release" and keys == {"skill"}:
        return {"skill": skill}
    if skill == "navigate" and keys == {"skill", "target"}:
        return {"skill": skill, "target": _target(value["target"])}
    if skill == "pick" and keys in ({"skill", "target"}, {"skill", "object_id"}):
        return {"skill": skill, "target": _object(value.get("target", value.get("object_id")))}
    if skill in ("place_on", "place_in") and keys in (
        {"skill", "object", "target"}, {"skill", "object_id", "target"},
    ):
        return {"skill": skill, "object": _object(value.get("object", value.get("object_id"))),
                "target": _object(value["target"])}
    raise ValueError("Expected navigate, move_base, rotate_base, pick, place_on, place_in, release or look with its required fields")


class SkillAPI:
    """Keep one queued or running operation. Only run_one invokes skills or scene reset.

    start() serves HTTP in the background. The simulator main thread calls
    set_state(ready=True, state={...}) after initialization, then polls run_one().
    Status and health requests read snapshots and never call into the simulator.
    """

    def __init__(self, host="127.0.0.1", port=18765, *, agent_socket=AGENT_SOCKET):
        if host not in ("localhost", "127.0.0.1"):
            raise ValueError("SkillAPI binds to IPv4 loopback only")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Invalid TCP port")
        self.host, self.port = "127.0.0.1", port
        self.agent_socket = agent_socket
        self._lock = threading.Lock()
        self._records = OrderedDict()
        self._active = self._latest = None
        self._cancel = threading.Event()
        self._ready = self._ever_ready = self._closed = False
        self._state = {}
        self._sample = None
        self._http = self._thread = None

    def start(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("The HTTP service has been closed")
            if self._http is not None:
                return
            import uvicorn
            from api.app import create_app

            config = uvicorn.Config(create_app(self), host=self.host, port=self.port, http="h11",
                                    ws="none", loop="asyncio", lifespan="off", proxy_headers=False,
                                    log_config=None, access_log=False, server_header=False,
                                    timeout_graceful_shutdown=10)
            server = uvicorn.Server(config)
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if os.name == "posix":
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((self.host, self.port))
                self.port = listener.getsockname()[1]

                def serve():
                    # Uvicorn leaves signal handlers alone outside the main thread.
                    with listener:
                        server.run(sockets=[listener])

                thread = threading.Thread(target=serve, name="stretch-fastapi", daemon=True)
                thread.start()
                limit = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() >= limit:
                        server.should_exit = True
                        thread.join(timeout=2)
                        raise RuntimeError("FastAPI failed to start")
                    time.sleep(.01)
            except BaseException:
                listener.close()
                raise
            self._http, self._thread = server, thread

    def set_state(self, *, ready=None, state=None, objects=None, pose=None, images=None):
        """Atomically publish status and optional observations from the simulator thread.

        Publish objects, pose and the available JPEGs together. Omit them for a
        status-only update. Taking the scene offline invalidates its observations.
        """
        if ready is not None and type(ready) is not bool:
            raise ValueError("ready must be a boolean")
        if state is not None and not isinstance(state, dict):
            raise ValueError("state must be a JSON object")
        snapshot = _json_copy(state) if state is not None else None
        sample = None
        if objects is not None or pose is not None or images is not None:
            if not all(isinstance(value, dict) for value in (objects, pose, images)):
                raise ValueError("Publish objects, pose and images together")
            if any(key not in pose or pose[key] != objects.get(key) for key in ("sample_id", "captured_at")):
                raise ValueError("Observation metadata must identify the same sample")
            if any(name not in ("head", "wrist") or not isinstance(data, bytes) or not data
                   for name, data in images.items()):
                raise ValueError("Expected nonempty JPEG bytes from head or wrist")
            sample = (_json_copy(objects), _json_copy(pose), images.copy())
        with self._lock:
            if ready is not None:
                self._ready = ready and not self._closed
                self._ever_ready = self._ever_ready or self._ready
            if snapshot is not None:
                self._state = snapshot
            if not self._ready:
                self._sample = None
            elif sample is not None:
                self._sample = sample

    def _observation(self, path):
        with self._lock:
            resetting = self._active is not None and self._records[self._active]["operation"] == "reset"
            if not self._ready or resetting or self._sample is None:
                raise _Problem(503, "Scene observations are not ready")
            objects, pose, images = self._sample
        # Published copies are replaced as a group and never mutated by the producer.
        if path == "/scene/objects":
            return objects, ()
        if path == "/robot/pose":
            return pose, ()
        data = images.get(_CAMERA_PATHS[path])
        if data is None:
            raise _Problem(503, "Camera image is not ready")
        return data, (("X-Sample-Id", str(pose["sample_id"])), ("X-Captured-At", str(pose["captured_at"])))

    def _health(self):
        with self._lock:
            return {"ok": True, "ready": self._ready}

    def _status(self):
        with self._lock:
            return {"ready": self._ready, "busy": self._active is not None, "active_action_id": self._active,
                    "last_action_id": self._latest, "state": copy.deepcopy(self._state)}

    def _get_action(self, uid):
        with self._lock:
            if uid not in self._records:
                raise _Problem(404, "Unknown action ID")
            return copy.deepcopy(self._records[uid])

    def _cancel_action(self, uid):
        with self._lock:
            row = self._records.get(uid)
            if row is None:
                raise _Problem(404, "Unknown action ID")
            if row["operation"] != "skill":
                raise _Problem(409, "Scene resets cannot be cancelled")
            if row["status"] == "cancelled":
                return copy.deepcopy(row)
            if self._active != uid:
                raise _Problem(409, "This action has already finished")
            if row["status"] == "queued":
                row.update(status="cancelled", ended_at=_utc())
                self._active = None
            else:
                self._cancel.set()
                row["status"] = "cancelling"
            return copy.deepcopy(row)

    def action_cancel_requested(self):
        """Read on the simulator thread between steps of the single active skill."""
        return self._cancel.is_set()

    def _submit(self, request, operation="skill"):
        with self._lock:
            if self._closed:
                raise _Problem(503, "The simulator is not ready")
            if self._active is not None:
                raise _Problem(409, "Another operation is queued or running")
            available = self._ever_ready if operation == "reset" else self._ready
            if not available:
                raise _Problem(503, "The simulator is not ready")
            uid = uuid.uuid4().hex
            row = {"id": uid, "operation": operation, "status": "queued", "request": request,
                   "result": None, "error": None, "submitted_at": _utc(), "started_at": None, "ended_at": None}
            if len(self._records) >= _MAX_HISTORY:
                self._records.popitem(last=False)
            self._records[uid] = row
            self._cancel.clear()
            self._active = self._latest = uid
            return copy.deepcopy(row)

    def run_one(self, execute, reset=None):
        """Run one accepted operation on the main thread, returning True if one was consumed.

        execute(request) returns the existing SKILL_* result. reset() independently
        returns a JSON report and may signal failure with success=False or an exception.
        The caller publishes readiness after it verifies the restored scene.
        """
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Only the simulator main thread may execute an operation")
        with self._lock:
            if self._closed or self._active is None:
                return False
            uid = self._active
            row = self._records[uid]
            operation = row["operation"]
            if row["status"] != "queued" or (operation == "skill" and not self._ready):
                return False
            row.update(status="running", started_at=_utc())
            request = copy.deepcopy(row["request"])
        result = error = None
        try:
            if operation == "reset":
                if reset is None:
                    raise RuntimeError("No scene reset handler is configured")
                output = reset()
                if not isinstance(output, dict):
                    raise ValueError("Scene reset must return a JSON object")
                result = _json_copy(output)
                if result.get("success") is False:
                    status = "failed"
                    reason = result.get("error") or ", ".join(result.get("failed_checks", []))
                    error = {"type": "SceneResetFailed", "message": reason or "Scene reset failed"}
                else:
                    status = "succeeded"
            else:
                output = execute(request)
                if not isinstance(output, dict) or output.get("status") not in _SKILL_TERMINALS:
                    raise ValueError("Executor returned an invalid terminal status")
                result = _json_copy(output)
                status = _SKILL_TERMINALS[result["status"]]
                if status in ("failed", "timed_out"):
                    error = {"type": result.get("error_type") or result["status"],
                             "message": result.get("error_message") or "The skill did not complete"}
        except Exception as exc:
            status = "timed_out" if isinstance(exc, TimeoutError) else "failed"
            error = {"type": type(exc).__name__, "message": str(exc)}
        with self._lock:
            row.update(status=status, result=result, error=error, ended_at=_utc())
            self._active = None
        return True

    def close(self):
        with self._lock:
            self._closed, self._ready = True, False
            if self._active is not None:
                row = self._records[self._active]
                if row["status"] == "queued":
                    row.update(status="failed", ended_at=_utc(),
                               error={"type": "ServiceClosed", "message": "Service closed before execution"})
                    self._active = None
            http, thread = self._http, self._thread
            self._http = self._thread = None
        if http is not None:
            http.should_exit = True
            thread.join()
