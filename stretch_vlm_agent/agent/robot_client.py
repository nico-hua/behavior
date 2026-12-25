"""Read a robot's mounted cameras and execute its configured HTTP skills."""
from datetime import datetime
from http.client import HTTPException
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


_STRETCH_SKILLS = {"get_robot_pose", "look", "look_at_gripper", "navigate", "move_base", "rotate_base",
                   "pick", "place_on", "place_in", "release"}
_ACTION_ID = re.compile(r"[a-f0-9]{32}")
_VECTOR = re.compile(r"\[\s*-?\d[^\[\]]*\]")
_CONNECTION_ERRORS = (OSError, URLError, HTTPException)
_READ_ERRORS = (_CONNECTION_ERRORS + (ValueError, TypeError, KeyError))
_MAX_BYTES = 4 * 1024 * 1024


class _HTTPFailure(OSError):
    def __init__(self, code, detail):
        self.code = code
        super().__init__(f"Robot HTTP {code}: {detail}")


def _timestamp(value):
    date = datetime.fromisoformat(value)
    if date.tzinfo is None:
        raise ValueError("Expected an offset-aware capture timestamp")
    return date


def _error(status, message, action_id=None):
    return {"status": status, "error": message, "action_id": action_id, "ended_at": None}


class RobotClient:
    def __init__(self, base_url, *, request_timeout=4.0, action_timeout=190.0,
                 frame_timeout=1.4, poll_interval=0.2, context=None,
                 cameras=("head", "wrist"), skills=_STRETCH_SKILLS):
        self.base_url = base_url.rstrip("/")
        self.cameras = tuple(cameras)
        self._skills = frozenset(skills) - {"observe"}
        # The fleet endpoint is already scoped to one robot. Only the host can
        # supply correlation IDs, and they belong to this dispatch alone.
        self._context = dict(context) if context is not None else None
        self.request_timeout = request_timeout
        self.action_timeout = action_timeout
        self.frame_timeout = frame_timeout
        self.poll_interval = poll_interval
        self._action_recorder = None
        self._cancel_event = None
        self._last_session = None
        self._delivered = {}
        self._deadline = float("inf")
        self._http = build_opener(ProxyHandler({}))

    def set_action_recorder(self, recorder):
        self._action_recorder = recorder

    def set_cancel_event(self, event):
        self._cancel_event = event

    def cancel_requested(self):
        return self._cancel_event is not None and self._cancel_event.is_set()

    def set_deadline(self, deadline):
        """Constrain this task's observations, submissions and polling (monotonic seconds)."""
        self._deadline = deadline

    def _request(self, path, *, deadline, body=None):
        timeout = min(self.request_timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("Robot request deadline reached")
        request = Request(self.base_url + path)
        if body is not None:
            request.data = json.dumps(body, allow_nan=False).encode()
            request.add_header("Content-Type", "application/json")
        try:
            connection = self._http.open(request, timeout=timeout)
        except HTTPError as exc:
            with exc:
                try:
                    value = json.loads(exc.read(8192))
                    detail = value.get("error") if isinstance(value, dict) else None
                except _READ_ERRORS:
                    detail = None
            raise _HTTPFailure(exc.code, str(detail or exc.reason)[:500]) from exc
        with connection as response:
            data = response.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise ValueError("Robot response exceeded size limit")
            return response.status, response.headers, data

    def _json(self, path, deadline):
        _, _, raw = self._request(path, deadline=deadline)
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Expected an object in the robot response")
        return value

    def _session(self, deadline):
        status = self._json("/status", deadline)
        session = status.get("state", {}).get("session")
        if not status.get("ready") or not session:
            raise ValueError("Robot scene is not ready")
        return session

    def confirm_session(self, expected):
        """A simulation restart during inference invalidates the last images."""
        try:
            return self._session(self._deadline) == expected
        except _READ_ERRORS:
            return False

    def _frame(self, name, after, deadline, previous_id):
        _, headers, data = self._request("/cameras/" + name, deadline=deadline)
        if headers.get_content_type() != "image/jpeg" or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            raise ValueError("Camera returned an invalid JPEG")
        captured_at = headers["X-Captured-At"]
        capture = _timestamp(captured_at)
        if after is not None and capture <= after:
            raise ValueError("Waiting for an image captured after the action")
        sample_id = int(headers["X-Sample-Id"])
        if sample_id < 0:
            raise ValueError("Invalid camera sample number")
        if sample_id <= previous_id:
            raise ValueError("Waiting for a camera sample newer than the last delivered image")
        return {"data": data, "sample_id": sample_id, "captured_at": captured_at}

    def _pause(self, interval, deadline):
        time.sleep(max(0.0, min(interval, deadline - time.monotonic())))

    def _empty_frames(self, reason):
        return {"session": "", **dict.fromkeys(self.cameras), "errors": dict.fromkeys(self.cameras, reason)}

    def observe(self, after=None):
        """Acquire fresh, session-checked frames; keep each camera's actual metadata."""
        try:
            earliest = _timestamp(after) if after is not None else None
        except (TypeError, ValueError):
            return self._empty_frames("Cannot verify image freshness: invalid action timestamp")
        deadline = min(self._deadline, time.monotonic() + self.frame_timeout)
        sample = self._empty_frames("Robot camera observation deadline reached")
        # Reserve time for a complete attempt rather than starting one just as the budget expires.
        while time.monotonic() < deadline:
            if self.cancel_requested():
                return self._empty_frames("Task cancellation requested")
            started = time.monotonic()
            try:
                session = self._session(deadline)
                previous = self._delivered if session == self._last_session else {}
                candidate = {"session": session, **dict.fromkeys(self.cameras), "errors": {}}
                for name in self.cameras:
                    try:
                        candidate[name] = self._frame(name, earliest, deadline, previous.get(name, -1))
                    except _READ_ERRORS as exc:
                        candidate["errors"][name] = str(exc)
                if self._session(deadline) != session:
                    raise ValueError("Scene changed while reading camera frames")
                sample = candidate
                if not sample["errors"] and len({sample[n]["sample_id"] for n in self.cameras}) == 1:
                    break
            except _READ_ERRORS as exc:
                sample = self._empty_frames(str(exc))
            delay = min(self.poll_interval, .05)
            elapsed = time.monotonic() - started
            if deadline - time.monotonic() < max(.03, 2 * elapsed + delay):
                break
            self._pause(delay, deadline)
        if sample["session"]:
            if sample["session"] != self._last_session:
                self._last_session = sample["session"]
                self._delivered = {}
            self._delivered.update({name: sample[name]["sample_id"] for name in self.cameras if sample[name]})
        return sample

    def _matches_task(self, row):
        if self._context is None:
            return True
        request = row.get("request")
        return isinstance(request, dict) and request.get("context") == self._context

    def _poll(self, action_id, deadline):
        path = "/actions/" + action_id
        cancel_sent = False
        stopping = False
        while time.monotonic() < deadline:
            try:
                if self.cancel_requested() and not cancel_sent:
                    if self._context is not None and not stopping:
                        # Bound cooperative cancellation even if the simulation
                        # stalls in a tick. Never claim that a timeout stopped it.
                        deadline = min(deadline, time.monotonic() + 5)
                        stopping = True
                    # Only this submission's acknowledged ID belongs to this task.
                    # The cancel endpoint is idempotent if its response is lost.
                    try:
                        self._request(path + "/cancel", deadline=deadline, body={})
                    except _HTTPFailure as exc:
                        if exc.code != 409:
                            raise
                        # The action can finish before its cancellation arrives.
                    cancel_sent = True
                row = self._json(path, deadline)
                if row.get("id") != action_id:
                    raise ValueError("Unexpected action record")
                if not self._matches_task(row):
                    return _error("unknown", "Action context mismatch", action_id)
                status = row["status"]
                if status in {"succeeded", "failed", "timed_out", "cancelled"}:
                    # Expose actuator feedback, not the executor's full diagnostic/world state.
                    result = row.get("result") or {}
                    feedback = result.get("api_result") or {}
                    summary = {k: feedback[k] for k in ("pan_deg", "tilt_deg", "target_pan_deg",
                               "target_tilt_deg", "actual_distance_m", "actual_angle_deg",
                               "base_xy_yaw", "controller_result", "held_object", "gripper_open", "retracted",
                               "placed_on") if k in feedback}
                    out = {"status": status, "action_id": action_id,
                           "ended_at": row.get("ended_at"), "feedback": summary}
                    if row.get("error"):
                        # Some controller diagnostics include simulator-only waypoint/target coordinates.
                        message = str(row["error"].get("message", "Robot skill failed"))
                        out["error"] = _VECTOR.sub("[coordinates]", message)[:500]
                    if self._action_recorder is not None:
                        try:
                            self._action_recorder.record(self._last_session, row)
                        except (OSError, ValueError) as exc:
                            out["archive_warning"] = f"Robot action diagnostics could not be saved: {type(exc).__name__}"
                    return out
                if status not in {"queued", "running", "cancelling"}:
                    raise ValueError("Unrecognized action state")
            except _HTTPFailure as exc:
                if exc.code == 404:
                    return _error("unknown", "Action record lost; check the robot before retrying", action_id)
                if exc.code not in (429, 500, 502, 503, 504):
                    return _error("unknown", f"Action lookup returned HTTP {exc.code}", action_id)
            except _READ_ERRORS:
                # A read-only query may be safely retried against the same action ID.
                pass
            self._pause(self.poll_interval, deadline)
        if self._context is not None and not cancel_sent:
            # The action was acknowledged, so a targeted stop is safe. A
            # cancellation acknowledgement alone does not confirm termination.
            try:
                self._request(path + "/cancel", deadline=time.monotonic() + 1., body={})
            except _READ_ERRORS:
                pass
        return _error("unknown", "Action polling deadline reached; execution may continue", action_id)

    def run_tool(self, name, args):
        if self.cancel_requested():
            return _error("cancelled", "Task cancellation requested before dispatch")
        if not isinstance(args, dict) or "skill" in args or "context" in args:
            return _error("failed", "Invalid skill arguments")
        if time.monotonic() >= self._deadline:
            return _error("failed", "Task deadline reached before dispatch")
        if name not in self._skills:
            return _error("failed", "Unsupported robot tool")
        if name == "get_robot_pose":
            if args:
                return _error("failed", "get_robot_pose accepts no arguments")
            try:
                path = "/pose" if self._context is not None else "/robot/pose"
                return {"status": "succeeded", "pose": self._json(path, self._deadline)}
            except _READ_ERRORS as exc:
                return _error("failed", f"Pose unavailable: {exc}")
        if self._action_recorder is not None:
            self._action_recorder.begin(self._last_session)
        deadline = min(self._deadline, time.monotonic() + self.action_timeout)
        try:
            if self.cancel_requested():
                return _error("cancelled", "Task cancellation requested before dispatch")
            # POST exactly once. A timeout can mean the request was accepted.
            body = {"skill": name, **args}
            if self._context is not None:
                body["context"] = self._context
            code, _, raw = self._request("/actions", deadline=deadline, body=body)
            row = json.loads(raw)
            if code != 202 or not isinstance(row, dict) or not _ACTION_ID.fullmatch(str(row.get("id", ""))):
                return _error("unknown", "Unconfirmed action submission; inspect the robot before retrying")
            if not self._matches_task(row):
                return _error("unknown", "Action acknowledgement has the wrong task context")
        except _HTTPFailure as exc:
            if (400 <= exc.code < 500 and exc.code != 408) or exc.code == 503:
                return _error("failed", str(exc))
            return _error("unknown", f"HTTP {exc.code}; action submission is unconfirmed")
        except _READ_ERRORS as exc:
            return _error("unknown", f"Action acknowledgement unavailable ({type(exc).__name__})")
        return self._poll(row["id"], deadline)
