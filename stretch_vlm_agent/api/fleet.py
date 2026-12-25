"""One loopback API per world. HTTP threads only handle copies of published state."""
import copy
import re
import threading
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from api.app import _empty_command, _parse, _read_body, base_app
from api.robot import SkillAPI, _MAX_BODY, _Problem, _json_copy, _object, _request, _utc
from robot.executor import parse_skill_step
from robot.serve import validate_viewer


def _context(value, session):
    if not isinstance(value, dict) or set(value) != {"run_id", "node_id", "task_id", "session"}:
        raise ValueError("Expected context with run_id, node_id, task_id and session")
    for name in ("run_id", "node_id"):
        _object(value[name])
    key = value["task_id"]
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key):
        raise ValueError("task_id must be a UUID")
    if value["session"] != session:
        raise _Problem(409, "Scene session changed")
    return value


class FleetAPI(SkillAPI):
    """The parent slot handles scene-wide resets. Child slots never bind ports."""

    def __init__(self, scene, session, port=18765, *, validate=None):
        super().__init__(port=port)
        self.scene, self.session, self.validate = scene, session, validate
        profiles = getattr(scene, "profiles", {})
        self.slots = {
            rid: SkillAPI(port=0, cameras=profiles.get(spec["type"], {}).get("cameras", ("head", "wrist")))
            for rid, spec in scene.robots.items()
        }
        # Guard cross-robot reservations, resets and snapshot publication atomically.
        self._lock = threading.RLock()
        for slot in self.slots.values():
            slot._lock = self._lock
        self._scene = {"scene_id": scene.id, "session": session, "digest": scene.digest,
                       "objects": [], "robots": {}, "stream": {}, "tick": 0, "reset_count": 0}
        self.stations = scene.by_role("navigation_station")
        self.occupied = {}
        self._physical = {}
        self._task_owner = {}

    def start(self):
        super().start(create_fleet_app)

    def robot(self, rid):
        if rid not in self.slots:
            raise _Problem(404, "Unknown robot ID")
        return self.slots[rid]

    def publish(self, tick, objects, robots, images, stream, *, captured_at=None, reset_count=0):
        sample = {"sample_id": tick, "tick": tick, "captured_at": captured_at or _utc(),
                  "session": self.session, "frame": "world"}
        with self._lock:
            self._scene.update(_json_copy({**sample, "robots": robots, "objects": objects,
                                          "stream": stream, "reset_count": reset_count}))
            self._physical = {row["id"]: row for row in self._scene["objects"]}
            self.set_state(ready=True, state={**sample, "stream": stream, "reset_count": reset_count})
            for rid, slot in self.slots.items():
                pose = {**sample, "id": rid, **robots[rid]}
                slot.set_state(ready=True, state={**pose, "scene": self.scene.id},
                               objects=sample, pose=pose, images=images[rid])

    def scene_state(self):
        with self._lock:
            snap = copy.deepcopy(self._scene)
            snap["ready"] = self._ready and not self._active
            for rid, slot in self.slots.items():
                row = snap["robots"].setdefault(rid, {})
                row.update(busy=slot._active is not None, active_action_id=slot._active,
                           last_action_id=slot._latest, type=self.scene.robots[rid]["type"])
            return snap

    def set_viewer(self, data):
        if not isinstance(data, dict):
            raise _Problem(400, "Expected a camera configuration")
        try:
            view = validate_viewer(**data)
        except (ValueError, TypeError, OverflowError) as exc:
            raise _Problem(400, str(exc)) from None
        with self._lock:
            if not self._ready:
                raise _Problem(503, "Scene not ready")
            if self._scene.get("viewer", {}).get("status") in ("queued", "running"):
                raise _Problem(409, "Viewer update already in progress")
            row = {"id": uuid.uuid4().hex, "status": "queued", **view}
            self._scene["viewer"] = row
            return copy.deepcopy(row)

    def apply_viewer(self, update):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Viewer updates require the simulation thread")
        with self._lock:
            row = self._scene.get("viewer")
            if not row or row["status"] != "queued":
                return
            row["status"] = "running"
        try:
            update(**{k: row[k] for k in ("camera_eye", "camera_target", "focal_length_mm")})
        except Exception as exc:
            with self._lock:
                row.update(status="failed", error=str(exc))
        else:
            with self._lock:
                row["status"] = "succeeded"

    def invalidate(self):
        with self._lock:
            self.set_state(ready=False)
            for slot in self.slots.values():
                slot.set_state(ready=False)

    def reset(self):
        with self._lock:
            if any(slot._active for slot in self.slots.values()):
                raise _Problem(409, "A robot is active")
            row = self._submit({}, operation="reset")
            self.invalidate()
            self.occupied.clear()
            return row

    def _resources(self, request):
        resources = {request[k] for k in ("target", "object") if k in request}
        if request["skill"] == "pick":
            item = self._physical.get(request["target"], {})
            resources.update(item.get("on", []))
            resources.update(item.get("inside", []))
        return resources

    def submit(self, rid, body):
        slot = self.robot(rid)
        if not isinstance(body, dict):
            raise _Problem(400, "Expected one skill object")
        request = body.copy()
        try:
            if "context" in request:
                context = _context(request.pop("context"), self.session)
            else:
                context = {"run_id": "manual", "node_id": "manual",
                           "task_id": uuid.uuid4().hex, "session": self.session}
            skill = request.get("skill")
            if self.validate is not None:
                if not isinstance(skill, str):
                    raise ValueError("Expected skill name")
                spec = self.scene.robots[rid]
                scope = {"robot_id": rid} if spec.get("workspace") else {}
                args = self.validate(self.scene, spec["type"], skill,
                                     {k: v for k, v in request.items() if k != "skill"}, **scope)
                request = {"skill": skill, **args}
                # Client-only tools such as observe must never enter the physics queue.
                parse_skill_step(request, stations=self.stations)
            else:
                request = _request(request, stations=self.stations)
            roles = {"pick": "graspable", "place_on": "surface", "place_in": "container", "look_at": "surface"}
            if skill in roles and request["target"] not in self.scene.by_role(roles[skill]):
                raise ValueError("Target does not support this skill")
            if "object" in request and request["object"] not in self.scene.by_role("graspable"):
                raise ValueError("Object must be graspable")
        except ValueError as exc:
            raise _Problem(400, str(exc)) from None
        request["context"] = context
        with self._lock:
            if self._active:
                raise _Problem(409, "Scene reset pending")
            if skill == "pick":
                workspace = self.scene.robots[rid].get("workspace") or {}
                surfaces = workspace.get("reachable_surfaces")
                current = self._physical.get(request["target"], {}).get("on", ())
                if surfaces is not None and not set(current).intersection(surfaces):
                    raise _Problem(409, "Object is not on a reachable surface")
            owner = (rid, context["run_id"], context["node_id"])
            key = context["task_id"]
            if self._task_owner.get(key, owner) != owner:
                raise _Problem(409, "Task already belongs to a different assignment")
            needed = self._resources(request)
            for other, other_slot in self.slots.items():
                if rid == other:
                    continue
                if self.occupied.get(other) in needed:
                    raise _Problem(409, "Station occupied by another robot")
                if other_slot._active:
                    active = other_slot._records[other_slot._active]["request"]
                    if self._resources(active) & needed:
                        raise _Problem(409, "Resource in use by another robot")
            if any(obj["id"] in needed and obj.get("held_by") not in (None, rid)
                   for obj in self._physical.values()):
                raise _Problem(409, "Object held by another robot")
            row = slot._submit(request)
            self._task_owner[key] = owner
            return row

    def begin(self, rid):
        """Called on the simulation thread. A command owns its slot until finish()."""
        with self._lock:
            slot = self.slots[rid]
            row = slot._records.get(slot._active)
            if not row or row["status"] != "queued":
                return None
            row.update(status="running", started_at=_utc())
            return copy.deepcopy(row)

    def finish(self, rid, row, *, objects=None):
        with self._lock:
            slot = self.slots[rid]
            if slot._active != row["id"]:
                raise RuntimeError("Action no longer owns its robot")
            if objects is not None:
                # Refresh ownership before releasing the slot, even between camera frames.
                self._physical = objects
            if row["status"] == "succeeded" and row["request"]["skill"] == "navigate":
                self.occupied[rid] = row["request"]["target"]
            slot._records[slot._active] = _json_copy(row)
            slot._active = None

    def close(self):
        for slot in self.slots.values():
            slot.close()
        super().close()


def create_fleet_app(api):
    app = base_app()
    app.title = "Behavior simulation"

    @app.get("/health")
    async def health():
        return api._health()

    @app.get("/scene/state")
    async def state():
        return api.scene_state()

    @app.put("/viewer/camera", status_code=202)
    async def viewer(request: Request):
        return api.set_viewer(_parse(await _read_body(request, _MAX_BODY)))

    @app.get("/robots/{rid}/status")
    async def status(rid: str):
        return api.robot(rid)._status()

    @app.get("/robots/{rid}/pose")
    async def pose(rid: str):
        return api.robot(rid)._observation("/robot/pose")[0]

    @app.get("/robots/{rid}/cameras/{name}")
    async def image(rid: str, name: str):
        slot = api.robot(rid)
        if name not in slot.cameras:
            raise _Problem(404, "Unknown camera")
        frame, headers = slot._observation("/cameras/" + name)
        return Response(frame, media_type="image/jpeg", headers=dict(headers))

    @app.post("/robots/{rid}/actions", status_code=202)
    async def submit(rid: str, request: Request):
        row = api.submit(rid, _parse(await _read_body(request, _MAX_BODY)))
        return JSONResponse(row, status_code=202, headers={"Location": f"/robots/{rid}/actions/{row['id']}"})

    @app.get("/robots/{rid}/actions/{uid}")
    async def action(rid: str, uid: str):
        return api.robot(rid)._get_action(uid)

    @app.post("/robots/{rid}/actions/{uid}/cancel")
    async def cancel(rid: str, uid: str, request: Request):
        await _empty_command(request, "cancel")
        row = api.robot(rid)._cancel_action(uid)
        return JSONResponse(row, status_code=202 if row["status"] == "cancelling" else 200)

    @app.post("/reset", status_code=202)
    async def reset(request: Request):
        await _empty_command(request, "reset")
        row = api.reset()
        return JSONResponse(row, status_code=202, headers={"Location": "/actions/" + row["id"]})

    @app.get("/actions/{uid}")
    async def reset_status(uid: str):
        return api._get_action(uid)

    return app
