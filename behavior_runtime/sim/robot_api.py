"""Thread-safe action queues and published observations for the simulation clock."""
import copy
import json
import os
import socket
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

from .http import Problem


_MAX_HISTORY = 128
_SKILL_TERMINALS = {
    "SKILL_SUCCEEDED": "succeeded", "SKILL_FAILED": "failed", "SKILL_TIMEOUT": "timed_out",
    "SKILL_CANCELLED": "cancelled",
}


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_copy(value):
    return json.loads(json.dumps(value, allow_nan=False))


class SkillAPI:
    """Own one action slot. The simulator thread advances skills and executes resets.

    start() serves HTTP in the background. The simulator main thread calls
    set_state(ready=True, state={...}) after initialization, then polls the slots.
    Status and health requests read snapshots and never call into the simulator.
    """

    def __init__(self, host="127.0.0.1", port=18765, *, cameras=()):
        if host not in ("localhost", "127.0.0.1"):
            raise ValueError("SkillAPI binds to IPv4 loopback only")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Invalid TCP port")
        self.host, self.port = "127.0.0.1", port
        self.cameras = frozenset(cameras)
        self._lock = threading.Lock()
        self._records = OrderedDict()
        self._active = self._latest = None
        self._cancel = threading.Event()
        self._ready = self._ever_ready = self._closed = False
        self._state = {}
        self._sample = None
        self._http = self._thread = None

    def start(self, app_factory):
        with self._lock:
            if self._closed:
                raise RuntimeError("The HTTP service has been closed")
            if self._http is not None:
                return
            import uvicorn

            config = uvicorn.Config(app_factory(self), host=self.host, port=self.port, http="h11",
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

                thread = threading.Thread(target=serve, name="simulation-fastapi", daemon=True)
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

    def set_state(self, *, ready=None, state=None, pose=None, images=None):
        """Atomically publish status and optional observations from the simulator thread.

        Publish the pose and available JPEGs together. Omit them for a
        status-only update. Taking the scene offline invalidates its observations.
        """
        if ready is not None and type(ready) is not bool:
            raise ValueError("ready must be a boolean")
        if state is not None and not isinstance(state, dict):
            raise ValueError("state must be a JSON object")
        snapshot = _json_copy(state) if state is not None else None
        sample = None
        if pose is not None or images is not None:
            if not isinstance(pose, dict) or not isinstance(images, dict):
                raise ValueError("Publish pose and images together")
            if not {"sample_id", "captured_at"} <= pose.keys():
                raise ValueError("Observation metadata must include sample_id and captured_at")
            if any(name not in self.cameras or not isinstance(data, bytes) or not data
                   for name, data in images.items()):
                raise ValueError("Expected nonempty JPEG bytes from a configured camera")
            sample = (_json_copy(pose), images.copy())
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

    def _observation(self):
        with self._lock:
            if not self._ready or self._sample is None:
                raise Problem(503, "Scene observations are not ready")
            return self._sample

    def pose(self):
        pose, _ = self._observation()
        return pose

    def camera(self, name):
        pose, images = self._observation()
        if name not in self.cameras:
            raise Problem(404, "Unknown camera")
        data = images.get(name)
        if data is None:
            raise Problem(503, "Camera image is not ready")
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
                raise Problem(404, "Unknown action ID")
            return copy.deepcopy(self._records[uid])

    def _cancel_action(self, uid):
        with self._lock:
            row = self._records.get(uid)
            if row is None:
                raise Problem(404, "Unknown action ID")
            if row["operation"] != "skill":
                raise Problem(409, "Scene resets cannot be cancelled")
            if row["status"] == "cancelled":
                return copy.deepcopy(row)
            if self._active != uid:
                raise Problem(409, "This action has already finished")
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
                raise Problem(503, "The simulator is not ready")
            if self._active is not None:
                raise Problem(409, "Another operation is queued or running")
            available = self._ever_ready if operation == "reset" else self._ready
            if not available:
                raise Problem(503, "The simulator is not ready")
            uid = uuid.uuid4().hex
            row = {"id": uid, "operation": operation, "status": "queued", "request": request,
                   "result": None, "error": None, "submitted_at": _utc(), "started_at": None, "ended_at": None}
            if len(self._records) >= _MAX_HISTORY:
                self._records.popitem(last=False)
            self._records[uid] = row
            self._cancel.clear()
            self._active = self._latest = uid
            return copy.deepcopy(row)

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
