"""Read mounted camera observations and execute the Stretch HTTP service's skills."""
from datetime import datetime
from http.client import HTTPException
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


_CAMERAS = ("head", "wrist")
_SKILLS = {"look", "look_at_gripper", "navigate", "move_base", "rotate_base", "pick", "place_on", "place_in", "release"}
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


def _empty_frames(reason):
    return {"session": "", "head": None, "wrist": None, "errors": {key: reason for key in _CAMERAS}}


class RobotClient:
    def __init__(self, base_url, *, request_timeout=4.0, action_timeout=190.0,
                 frame_timeout=1.4, poll_interval=0.2):
        self.base_url = base_url.rstrip("/")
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

    def observe(self, after=None):
        """Acquire fresh, session-checked frames; keep each camera's actual metadata."""
        try:
            earliest = _timestamp(after) if after is not None else None
        except (TypeError, ValueError):
            return _empty_frames("Cannot verify image freshness: invalid action timestamp")
        deadline = min(self._deadline, time.monotonic() + self.frame_timeout)
        sample = _empty_frames("Robot camera observation deadline reached")
        # Reserve time for a complete attempt rather than starting one just as the budget expires.
        while time.monotonic() < deadline:
            if self.cancel_requested():
                return _empty_frames("Task cancellation requested")
            started = time.monotonic()
            try:
                session = self._session(deadline)
                previous = self._delivered if session == self._last_session else {}
                candidate = {"session": session, "head": None, "wrist": None, "errors": {}}
                for name in _CAMERAS:
                    try:
                        candidate[name] = self._frame(name, earliest, deadline, previous.get(name, -1))
                    except _READ_ERRORS as exc:
                        candidate["errors"][name] = str(exc)
                if self._session(deadline) != session:
                    raise ValueError("Scene changed while reading camera frames")
                sample = candidate
                h, w = sample["head"], sample["wrist"]
                if h and w and h["sample_id"] == w["sample_id"]:
                    break
            except _READ_ERRORS as exc:
                sample = _empty_frames(str(exc))
            delay = min(self.poll_interval, .05)
            elapsed = time.monotonic() - started
            if deadline - time.monotonic() < max(.03, 2 * elapsed + delay):
                break
            self._pause(delay, deadline)
        if sample["session"]:
            if sample["session"] != self._last_session:
                self._last_session = sample["session"]
                self._delivered = {}
            self._delivered.update({name: sample[name]["sample_id"] for name in _CAMERAS if sample[name]})
        return sample

    def _poll(self, action_id, deadline):
        path = "/actions/" + action_id
        cancel_sent = False
        while time.monotonic() < deadline:
            try:
                if self.cancel_requested() and not cancel_sent:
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
                status = row["status"]
                if status in {"succeeded", "failed", "timed_out", "cancelled"}:
                    # Expose actuator feedback, not the executor's full diagnostic/world state.
                    result = row.get("result") or {}
                    feedback = result.get("api_result") or {}
                    summary = {k: feedback[k] for k in ("pan_deg", "tilt_deg", "target_pan_deg",
                               "target_tilt_deg", "actual_distance_m", "actual_angle_deg",
                               "base_xy_yaw", "controller_result") if k in feedback}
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
        return _error("unknown", "Action polling deadline reached; execution may continue", action_id)

    def run_tool(self, name, args):
        if self.cancel_requested():
            return _error("cancelled", "Task cancellation requested before dispatch")
        if not isinstance(args, dict) or "skill" in args:
            return _error("failed", "Invalid skill arguments")
        if time.monotonic() >= self._deadline:
            return _error("failed", "Task deadline reached before dispatch")
        if name == "get_robot_pose":
            if args:
                return _error("failed", "get_robot_pose accepts no arguments")
            try:
                return {"status": "succeeded", "pose": self._json("/robot/pose", self._deadline)}
            except _READ_ERRORS as exc:
                return _error("failed", f"Pose unavailable: {exc}")
        if name not in _SKILLS:
            return _error("failed", "Unsupported robot tool")
        if self._action_recorder is not None:
            self._action_recorder.begin(self._last_session)
        deadline = min(self._deadline, time.monotonic() + self.action_timeout)
        try:
            if self.cancel_requested():
                return _error("cancelled", "Task cancellation requested before dispatch")
            # POST exactly once. A timeout can mean the request was accepted.
            code, _, raw = self._request("/actions", deadline=deadline, body={"skill": name, **args})
            row = json.loads(raw)
            if code != 202 or not isinstance(row, dict) or not _ACTION_ID.fullmatch(str(row.get("id", ""))):
                return _error("unknown", "Unconfirmed action submission; inspect the robot before retrying")
        except _HTTPFailure as exc:
            if (400 <= exc.code < 500 and exc.code != 408) or exc.code == 503:
                return _error("failed", str(exc))
            return _error("unknown", f"HTTP {exc.code}; action submission is unconfirmed")
        except _READ_ERRORS as exc:
            return _error("unknown", f"Action acknowledgement unavailable ({type(exc).__name__})")
        return self._poll(row["id"], deadline)
