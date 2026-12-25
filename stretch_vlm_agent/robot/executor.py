"""Drive a robot adapter, notify public monitors and append a local diagnostic JSONL record."""

import json
import math
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from robot.base_motion import BASE_MOTIONS, base_motion_target
from robot.props import navigation_station


_PLACEMENT_FIELDS = {"object_id": ("object", "object_id"), "target": ("target",)}
_FIELDS = {
    "navigate": {"target": ("target",)},
    "pick": {"object_id": ("target", "object_id")},
    "place_on": _PLACEMENT_FIELDS,
    "place_in": _PLACEMENT_FIELDS,
    "release": {},
    "look_at_gripper": {},
    "look_at": {"target": ("target",)},
    "get_gripper_state": {},
    "retract": {},
}
_PUBLIC_FIELDS = ("phase", "arm_joint_positions", "gripper_joint_positions",
                  "base_command", "gripper_command")
_MONITOR_CONTEXT_FIELDS = (
    "skill_id", "skill", "target", "object_id", "robot_id", "status",
    "start_time", "end_time", "steps", "start_step", "end_step", "phase", "error_type",
)
_SAMPLE_INTERVAL = 25


class _SkillCancelled(Exception):
    pass


def _monitor_context(ctx):
    return {key: ctx[key] for key in _MONITOR_CONTEXT_FIELDS}


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_copy(value):
    return json.loads(json.dumps(value, allow_nan=False))


def _identifier(value):
    return value if isinstance(value, str) and value.strip() else None


# Stretch URDF limits for joint_head_pan and joint_head_tilt, exposed in degrees.
_LOOK_LIMITS = {"pan_deg": (math.degrees(-3.9), math.degrees(1.5)),
                "tilt_deg": (math.degrees(-1.53), math.degrees(.79))}


def look_target(step):
    """Validate and preserve the supplied absolute axes; omitted axes stay held."""
    axes = set(step) - {"skill"}
    if not axes or not axes <= _LOOK_LIMITS.keys():
        raise ValueError("look accepts pan_deg, tilt_deg, or both")
    target = {}
    for axis, (lower, upper) in _LOOK_LIMITS.items():
        if axis in step:
            value = step[axis]
            if type(value) not in (int, float) or not lower <= value <= upper:
                raise ValueError(f"{axis} must be a finite number from {lower} to {upper}")
            target[axis] = float(value)
    return target


def parse_skill_step(step, *, stations=None):
    if not isinstance(step, dict):
        raise TypeError("A skill step must be a JSON object")
    skill = _identifier(step.get("skill"))
    if skill in BASE_MOTIONS:
        return skill, base_motion_target(step), None
    if skill == "look":
        return skill, look_target(step), None
    if skill not in _FIELDS:
        raise ValueError("Expected a skill name from " + ", ".join((*_FIELDS, "look", *BASE_MOTIONS)))
    allowed = {"skill"}
    values = {}
    for field, aliases in _FIELDS[skill].items():
        allowed.update(aliases)
        present = [key for key in aliases if key in step]
        if len(present) != 1:
            raise ValueError(f"{skill} requires exactly one of " + ", ".join(aliases))
        value = step[present[0]]
        if skill == "navigate":
            values[field] = navigation_station(value, stations)
        else:
            if _identifier(value) is None:
                raise ValueError(f"{present[0]} must be a nonempty string")
            values[field] = value
    unknown = set(step) - allowed
    if unknown:
        names = ", ".join(sorted(str(key) for key in unknown))
        raise ValueError(f"Unexpected fields for {skill} ({names})")
    object_id = values.get("object_id")
    target = object_id if skill == "pick" else values.get("target")
    return skill, target, object_id


class RobotSkillExecutor:
    """Serialize skill requests for an adapter and notify read-only observers.

    The adapter owns the simulator, yields one action at a time and exposes a
    monotonically increasing step_count. Its generator may return public API
    metadata. Wall-clock deadlines are checked across synchronous adapter calls.
    The caller and local event_path retain backend diagnostics. Live monitors receive
    request identifiers, timing, status, error type and public observations.
    """

    def __init__(self, adapter, event_path: Path, monitors=(), max_steps=600, timeout_s=120,
                 cancel_requested=None, event_context=None):
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 0:
            raise ValueError("max_steps must be a nonnegative integer")
        if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
                or not math.isfinite(timeout_s) or timeout_s < 0):
            raise ValueError("timeout_s must be finite and nonnegative")
        self.adapter = adapter
        self.event_path = Path(event_path)
        self.event_path.parent.mkdir(parents=True, exist_ok=True)
        self.monitors = tuple(monitors)
        self.max_steps = max_steps
        self.timeout_s = timeout_s
        self.cancel_requested = cancel_requested
        self.event_context = event_context or {}
        self._lock = threading.Lock()

    def navigate(self, target):
        return self.execute_step({"skill": "navigate", "target": target})

    def pick(self, object_id):
        return self.execute_step({"skill": "pick", "target": object_id})

    def place_on(self, object_id, target):
        return self.execute_step({"skill": "place_on", "object": object_id, "target": target})

    def place_in(self, object_id, target):
        return self.execute_step({"skill": "place_in", "object": object_id, "target": target})

    def release(self):
        return self.execute_step({"skill": "release"})

    def execute_step(self, step):
        """Submit a plan step and return its terminal result, including validation errors."""
        with self._lock:
            commands = self.control_steps(step)
            try:
                action = next(commands)
                while True:
                    try:
                        raw = self.adapter.hold_position() if action is None else self.adapter.step(action)
                    except Exception as exc:
                        action = commands.throw(exc)
                    else:
                        action = commands.send(raw)
            except StopIteration as done:
                return done.value

    def control_steps(self, step):
        """Yield one command per tick (None = brake), receiving the post-tick measurement."""
        validation_error = None
        try:
            skill, target, object_id = parse_skill_step(step, stations=getattr(self.adapter, "stations", None))
        except (TypeError, ValueError) as exc:
            validation_error = exc
            raw = step if isinstance(step, dict) else {}
            skill = _identifier(raw.get("skill"))
            target = _identifier(raw.get("target"))
            object_id = _identifier(raw.get("object", raw.get("object_id")))
        return (yield from self._execute(skill, target, object_id, validation_error))

    def _event(self, ctx, **details):
        event = {**self.event_context, "record_scope": "local_diagnostics", "timestamp": _utc_now(),
                 "event": ctx["status"], **ctx, **details}
        line = json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with self.event_path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def _notify(self, hook, errors, ctx, *payload):
        public_ctx = _monitor_context(ctx)
        for monitor in self.monitors:
            try:
                callback = getattr(monitor, hook, None)
                if callback is not None:
                    callback(deepcopy(public_ctx), *(deepcopy(item) for item in payload))
            except Exception as exc:
                errors.append({"monitor": type(monitor).__name__, "hook": hook,
                               "error_type": type(exc).__name__, "error_message": str(exc)})

    def _phase(self):
        phase = getattr(self.adapter, "phase", None)
        return phase if isinstance(phase, str) else None

    def _public_observation(self, raw):
        if not isinstance(raw, dict):
            raise TypeError("The adapter must return a public observation dictionary")
        observation = {key: raw[key] for key in _PUBLIC_FIELDS if key in raw}
        observation["step"] = self.adapter.step_count
        if observation.get("phase") is None:
            observation["phase"] = self._phase()
        return _json_copy(observation)

    def _check_time(self, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Skill exceeded its wall-clock budget of {self.timeout_s} seconds")

    def _execute(self, skill, target, object_id, validation_error):
        start_step = self.adapter.step_count
        deadline = time.monotonic() + self.timeout_s
        ctx = {
            "skill_id": uuid.uuid4().hex, "skill": skill, "target": target,
            "object_id": object_id, "robot_id": self.adapter.robot_id,
            "status": "SKILL_STARTED", "start_time": _utc_now(), "end_time": None,
            "steps": 0, "start_step": start_step, "end_step": start_step,
            "phase": None, "api_result": None,
            "error_type": None, "error_message": None,
        }
        monitor_errors = []
        samples = []
        old_id = getattr(self.adapter, "current_skill_id", None)
        old_skill = getattr(self.adapter, "current_skill", None)
        self.adapter.current_skill_id = ctx["skill_id"]
        self.adapter.current_skill = skill
        try:
            self._event(ctx)
            self._notify("on_skill_start", monitor_errors, ctx)
            ctx["status"] = "SKILL_RUNNING"
            self._event(ctx)
            failure = validation_error
            if failure is None:
                try:
                    yield from self._drive(ctx, deadline, samples, monitor_errors)
                except Exception as exc:
                    failure = exc
            ctx["end_step"] = self.adapter.step_count
            ctx["steps"] = ctx["end_step"] - start_step
            ctx["end_time"] = _utc_now()
            ctx["status"] = "SKILL_SUCCEEDED"
            if isinstance(failure, _SkillCancelled):
                ctx["status"] = "SKILL_CANCELLED"
            elif failure is not None:
                ctx["status"] = "SKILL_TIMEOUT" if isinstance(failure, TimeoutError) else "SKILL_FAILED"
                ctx["error_type"] = type(failure).__name__
                ctx["error_message"] = str(failure)
            result = {**ctx, "intermediate_states": samples, "monitor_errors": monitor_errors}
            public_result = {**_monitor_context(ctx), "intermediate_states": samples}
            self._notify("on_skill_finish", monitor_errors, ctx, public_result)
            self._event(result)
            return result
        finally:
            self.adapter.current_skill_id = old_id
            self.adapter.current_skill = old_skill

    def _drive(self, ctx, deadline, samples, monitor_errors):
        self._check_time(deadline)
        target = None if ctx["skill"] == "pick" else deepcopy(ctx["target"])
        actions = iter(self.adapter.actions(ctx["skill"], target=target, object_id=ctx["object_id"]))
        last = None
        completed = False
        try:
            while True:
                # Check between complete control ticks: each yielded command has
                # already been applied, including the current gripper setpoint.
                if self.cancel_requested is not None and self.cancel_requested():
                    last = self._public_observation((yield None))
                    ctx["end_step"] = self.adapter.step_count
                    ctx["steps"] = ctx["end_step"] - ctx["start_step"]
                    ctx["phase"] = last["phase"]
                    raise _SkillCancelled()
                self._check_time(deadline)
                try:
                    action = next(actions)
                except StopIteration as finished:
                    self._check_time(deadline)
                    if finished.value is not None:
                        if not isinstance(finished.value, dict):
                            raise TypeError("Skill generator metadata must be a dictionary")
                        ctx["api_result"] = _json_copy(finished.value)
                    completed = True
                    return
                self._check_time(deadline)
                # Requesting the next action distinguishes an exactly exhausted
                # generator from a skill that needs one step beyond its budget.
                if ctx["steps"] >= self.max_steps:
                    raise TimeoutError(f"Skill exceeded its budget of {self.max_steps} simulation steps")
                raw = yield action
                ctx["end_step"] = self.adapter.step_count
                ctx["steps"] = ctx["end_step"] - ctx["start_step"]
                last = self._public_observation(raw)
                ctx["phase"] = last["phase"]
                if (not samples or ctx["steps"] % _SAMPLE_INTERVAL == 0
                        or last["phase"] != samples[-1]["phase"]):
                    samples.append(last)
                    self._event(ctx, observation=last)
                self._notify("on_skill_step", monitor_errors, ctx, last)
        finally:
            try:
                if last is not None and (not samples or last["step"] != samples[-1]["step"]):
                    samples.append(last)
                    self._event(ctx, observation=last)
            finally:
                close = getattr(actions, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception as exc:
                        if completed:
                            raise
                        ctx["cleanup_error"] = {"error_type": type(exc).__name__, "error_message": str(exc)}
