"""One loopback API per world. HTTP threads only handle copies of published state."""
import copy
import math
import re
import threading
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from robot_agent.skills import validate_action

from .http import MAX_BODY, Problem, base_app, empty_command, identifier, parse_json, read_body
from .robot_api import SkillAPI, _json_copy, _utc
from .viewer import validate_viewer


def _context(value, session):
    if not isinstance(value, dict) or set(value) != {"run_id", "node_id", "task_id", "session"}:
        raise ValueError("Expected context with run_id, node_id, task_id and session")
    for name in ("run_id", "node_id"):
        identifier(value[name])
    key = value["task_id"]
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key):
        raise ValueError("task_id must be a UUID")
    if value["session"] != session:
        raise Problem(409, "Scene session changed")
    return value


class FleetAPI(SkillAPI):
    """The parent slot handles scene-wide resets. Child slots never bind ports."""

    def __init__(self, scene, session, port=18765, *, seed=40, variant="default"):
        super().__init__(port=port)
        self.scene, self.session = scene, session
        self.slots = {
            rid: SkillAPI(port=0, cameras=scene.profiles[spec["type"]]["cameras"])
            for rid, spec in scene.robots.items()
        }
        # Guard cross-robot reservations, resets and snapshot publication atomically.
        self._lock = threading.RLock()
        for slot in self.slots.values():
            slot._lock = self._lock
        self._scene = {"scene_id": scene.id, "session": session, "digest": scene.digest,
                       "seed": seed, "variant": variant,
                       "objects": [], "robots": {}, "stream": {}, "tick": 0, "reset_count": 0}
        self.occupied = {}
        self._station_xy = {}
        self.mounted = {}
        self._reserved = {}
        self._generation = 0
        self._physical = {}
        self._task_owner = {}

    def start(self):
        super().start(create_fleet_app)

    def robot(self, rid):
        if rid not in self.slots:
            raise Problem(404, "Unknown robot ID")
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
                self._release_departed(rid, robots[rid].get("position_m"))
                pose = {**sample, "id": rid, **robots[rid]}
                slot.set_state(ready=True, state={**pose, "scene": self.scene.id},
                               pose=pose, images=images[rid])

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
            raise Problem(400, "Expected a camera configuration")
        try:
            view = validate_viewer(**data)
        except (ValueError, TypeError, OverflowError) as exc:
            raise Problem(400, str(exc)) from None
        with self._lock:
            if not self._ready:
                raise Problem(503, "Scene not ready")
            if self._scene.get("viewer", {}).get("status") in ("queued", "running"):
                raise Problem(409, "Viewer update already in progress")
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
                raise Problem(409, "A robot is active")
            row = self._submit({}, operation="reset")
            self.invalidate()
            self._generation += 1
            self._scene.update(objects=[], robots={})
            self.occupied.clear()
            self._station_xy.clear()
            self._reserved.clear()
            self._physical.clear()
            for slot in self.slots.values():
                slot._latest = None
                slot._records.clear()
                slot._cancel.clear()
                slot._state.clear()
            return row

    def run_reset(self, reset):
        """Consume the world reset slot on the simulation thread. Skills use begin/finish."""
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Only the simulator main thread may restore the scene")
        with self._lock:
            if self._closed or self._active is None:
                return False
            row = self._records[self._active]
            if row["status"] != "queued":
                return False
            row.update(status="running", started_at=_utc())
        result = error = None
        try:
            result = _json_copy(reset())
            if not isinstance(result, dict) or result.get("success") is not True:
                reason = result.get("error") if isinstance(result, dict) else None
                status = "failed"
                error = {"type": "SceneResetFailed", "message": reason or "Scene reset failed"}
            else:
                status = "succeeded"
        except Exception as exc:
            status = "timed_out" if isinstance(exc, TimeoutError) else "failed"
            error = {"type": type(exc).__name__, "message": str(exc)}
        with self._lock:
            row.update(status=status, result=result, error=error, ended_at=_utc())
            self._active = None
        return True

    def _resources(self, rid, request):
        """Reserve every referenced object, including custom skill parameters."""
        profile = self.scene.profiles[self.scene.robots[rid]["type"]]
        skill = profile["skills"][request["skill"]]
        fields = (key for key, param in skill["parameters"].items() if param["type"] == "object_ref")
        resources = {request[k] for k in fields if k in request}
        resources.update(self.mounted.get(rid, ()))
        resources.update(key for key, obj in self._physical.items() if obj.get("held_by") == rid)
        if request["skill"] == "pick":
            item = self._physical.get(request["target"], {})
            resources.update(item.get("on", []))
            resources.update(item.get("inside", []))
        return resources

    def submit(self, rid, body):
        slot = self.robot(rid)
        if not isinstance(body, dict):
            raise Problem(400, "Expected one skill object")
        request = body.copy()
        try:
            if "context" in request:
                context = _context(request.pop("context"), self.session)
            else:
                context = {"run_id": "manual", "node_id": "manual",
                           "task_id": uuid.uuid4().hex, "session": self.session}
            skill = request.pop("skill", None)
            if not isinstance(skill, str):
                raise ValueError("Expected skill name")
            spec = self.scene.robots[rid]
            args = validate_action(self.scene, spec["type"], skill, request, robot_id=rid)
            request = {"skill": skill, **args}
        except ValueError as exc:
            raise Problem(400, str(exc)) from None
        request["context"] = context
        with self._lock:
            if self._active:
                raise Problem(409, "Scene reset pending")
            if skill == "pick":
                workspace = spec.get("workspace") or {}
                surfaces = workspace.get("reachable_surfaces")
                current = self._physical.get(request["target"], {}).get("on", ())
                if surfaces is not None and not set(current).intersection(surfaces):
                    raise Problem(409, "Object is not on a reachable surface")
            # Keep old task IDs bound to their original trial so a late retry
            # can never append new physics records to a previous trial.
            owner = (self._generation, rid, context["run_id"], context["node_id"])
            key = context["task_id"]
            if self._task_owner.get(key, owner) != owner:
                raise Problem(409, "Task already belongs to a different assignment")
            needed = self._resources(rid, request)
            for other, other_slot in self.slots.items():
                if rid == other:
                    continue
                if self.occupied.get(other) in needed:
                    raise Problem(409, "Station occupied by another robot")
                if other_slot._active and self._reserved[other] & needed:
                    raise Problem(409, "Resource in use by another robot")
            if any(obj["id"] in needed and obj.get("held_by") not in (None, rid)
                   for obj in self._physical.values()):
                raise Problem(409, "Object held by another robot")
            row = slot._submit(request)
            # Keep the source surface reserved even after the object lifts.
            self._reserved[rid] = needed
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

    def _release_departed(self, rid, position):
        if (position is not None and rid in self._station_xy
                and math.dist(position[:2], self._station_xy[rid]) > .2):
            self._station_xy.pop(rid)
            self.occupied.pop(rid, None)

    def finish(self, rid, row, *, objects=None, position=None):
        with self._lock:
            slot = self.slots[rid]
            if slot._active != row["id"]:
                raise RuntimeError("Action no longer owns its robot")
            if objects is not None:
                # Refresh ownership before releasing the slot, even between camera frames.
                self._physical = objects
            if position is None:
                position = self._scene["robots"].get(rid, {}).get("position_m")
            self._release_departed(rid, position)
            if (row["status"] == "succeeded" and row["request"]["skill"] in ("navigate", "dock", "transport")
                    and "target" in row["request"]):
                self.occupied[rid] = row["request"]["target"]
                if position is not None:
                    self._station_xy[rid] = tuple(map(float, position[:2]))
            slot._records[slot._active] = _json_copy(row)
            self._reserved.pop(rid, None)
            slot._active = None

    def close(self):
        for slot in self.slots.values():
            slot.close()
        super().close()


def create_fleet_app(api):
    app = base_app()

    @app.get("/health")
    async def health():
        return api._health()

    @app.get("/scene/state")
    async def state():
        return api.scene_state()

    @app.put("/viewer/camera", status_code=202)
    async def viewer(request: Request):
        return api.set_viewer(parse_json(await read_body(request, MAX_BODY)))

    @app.get("/robots/{rid}/status")
    async def status(rid: str):
        return api.robot(rid)._status()

    @app.get("/robots/{rid}/pose")
    async def pose(rid: str):
        return api.robot(rid).pose()

    @app.get("/robots/{rid}/cameras/{name}")
    async def image(rid: str, name: str):
        frame, headers = api.robot(rid).camera(name)
        return Response(frame, media_type="image/jpeg", headers=dict(headers))

    @app.post("/robots/{rid}/actions", status_code=202)
    async def submit(rid: str, request: Request):
        row = api.submit(rid, parse_json(await read_body(request, MAX_BODY)))
        return JSONResponse(row, status_code=202, headers={"Location": f"/robots/{rid}/actions/{row['id']}"})

    @app.get("/robots/{rid}/actions/{uid}")
    async def action(rid: str, uid: str):
        return api.robot(rid)._get_action(uid)

    @app.post("/robots/{rid}/actions/{uid}/cancel")
    async def cancel(rid: str, uid: str, request: Request):
        await empty_command(request, "cancel")
        row = api.robot(rid)._cancel_action(uid)
        return JSONResponse(row, status_code=202 if row["status"] == "cancelling" else 200)

    @app.post("/reset", status_code=202)
    async def reset(request: Request):
        await empty_command(request, "reset")
        row = api.reset()
        return JSONResponse(row, status_code=202, headers={"Location": "/actions/" + row["id"]})

    @app.get("/actions/{uid}")
    async def reset_status(uid: str):
        return api._get_action(uid)

    return app
