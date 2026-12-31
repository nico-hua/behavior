"""Compile one scene and its versioned type profiles for both processes."""

from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from . import ROOT
from robot_agent.plugin import load_plugin
from robot_agent.skills import function_tools, validate_skills

DEFAULT_SCENE = ROOT / "configs/scenes/rs_int.yaml"
TYPES = ROOT / "configs/robot_types"
Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")]
Vec3 = Annotated[list[float], Field(min_length=3, max_length=3)]
Role = Literal["graspable", "surface", "container", "navigation_station", "obstacle", "observable", "single_slot"]


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        # YAML 1.1 also treats the unquoted relationship key 'on' as True.
        for key, _ in node.value:
            if key.value == "on":
                key.tag = "tag:yaml.org,2002:str"
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError("duplicate YAML keys")
        return result


def read_yaml(path: Path) -> dict:
    try:
        data = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=_Loader)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot load {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a mapping in {path}")
    return data


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Room(Strict):
    id: Id
    description: str = ""
    simulation: dict


class Approach(Strict):
    offset_xy: list[float] = Field(min_length=2, max_length=2)
    yaw_deg: float = 0


class Object(Strict):
    id: Id
    name: str = Field(min_length=1)
    description: str = ""
    roles: list[Role] = Field(min_length=1)
    simulation: dict
    initial_relations: dict[Literal["on", "inside"], Id] = Field(default_factory=dict)
    approach: Approach | None = None
    placement_radius_m: float | None = Field(default=None, gt=0)
    max_tilt_deg: float | None = Field(default=None, ge=0, le=180)


class Workspace(Strict):
    reachable_surfaces: list[Id]
    # Calibration: physical devices and fixtures associated with an adapter.
    bindings: dict[Id, Id | list[Id]] = Field(default_factory=dict)


class Robot(Strict):
    id: Id
    type: Id
    description: str = ""
    position: Vec3
    orientation: list[float] = Field(default_factory=lambda: [0., 0., 0., 1.], min_length=4, max_length=4)
    workspace: Workspace | None = None


class Stream(Strict):
    camera_eye: Vec3 | None = None
    camera_target: Vec3 | None = None
    focal_length_mm: float = Field(default=12.5, gt=0)

    @model_validator(mode="after")
    def validate_distance(self):
        if self.camera_eye and self.camera_target and math.dist(self.camera_eye, self.camera_target) < 1e-6:
            raise ValueError("Camera position and target must differ")
        return self


class Layout(Strict):
    version: Literal[1]
    scene: Room
    environment: dict
    render: dict = Field(default_factory=dict)
    task: dict = Field(default_factory=lambda: {"type": "DummyTask"})
    objects: list[Object]
    robots: list[Robot] = Field(min_length=1)
    stream: Stream = Field(default_factory=Stream)

    @model_validator(mode="after")
    def check_layout(self):
        names = [o.id for o in self.objects + self.robots]
        if len(set(names)) != len(names):
            raise ValueError("Robot and object IDs must be unique")
        if not self.scene.simulation.get("scene_model") or self.scene.simulation.get("include_robots"):
            raise ValueError("Set scene_model and declare robots explicitly")
        roles = {o.id: o.roles for o in self.objects}
        for robot in self.robots:
            if not math.isclose(math.hypot(*robot.orientation), 1, abs_tol=1e-4):
                raise ValueError(f"{robot.id} orientation must be a unit quaternion (xyzw)")
            if robot.workspace:
                for key, value in robot.workspace.bindings.items():
                    refs = value if isinstance(value, list) else [value]
                    if not refs or len(refs) != len(set(refs)) or set(refs) - roles.keys():
                        raise ValueError(f"{robot.id} has invalid object binding {key}")
                surfaces = robot.workspace.reachable_surfaces
                if len(surfaces) != len(set(surfaces)):
                    raise ValueError(f"Duplicate reachable surface for {robot.id}")
                for target in surfaces:
                    if "surface" not in roles.get(target, []):
                        raise ValueError(f"{robot.id} has invalid reachable surface {target}")
        for obj in self.objects:
            if "name" in obj.simulation or "type" not in obj.simulation:
                raise ValueError(f"{obj.id} needs a simulation type and inherits its name from id")
            if "single_slot" in obj.roles and "surface" not in obj.roles:
                raise ValueError(f"{obj.id} must be a surface to use single_slot")
            if "navigation_station" in obj.roles and not obj.approach:
                raise ValueError(f"{obj.id} needs an approach offset")
            for rel, target in obj.initial_relations.items():
                required = {"on": "surface", "inside": "container"}[rel]
                if obj.id == target or required not in roles.get(target, []):
                    raise ValueError(f"Invalid initial relationship {obj.id} {rel} {target}")
        return self


class Camera(Strict):
    link: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Profile(Strict):
    type: Id
    description: str
    implementation: dict[Literal["controller", "agent"], Id]
    simulation: dict
    cameras: dict[Id, Camera] = Field(min_length=1)
    limitations: list[str]
    skills: dict[Id, dict] = Field(min_length=1)

    @model_validator(mode="after")
    def check_camera_names(self):
        # Frame names share the observation/event namespace for replay compatibility.
        reserved = {"session", "errors", "event", "step", "at", "seq", "evidence_ref", "run_id", "node_id", "task_id", "robot_id"}
        if conflicts := reserved.intersection(self.cameras):
            raise ValueError(f"Camera names conflict with event metadata: {sorted(conflicts)}")
        return self


class SceneCatalog:
    def __init__(self, layout: Layout, profiles: dict):
        self.id = layout.scene.id
        self.description = layout.scene.description
        self.layout = layout.model_dump(exclude_none=True)
        self.stream = self.layout["stream"]
        self.objects = {o["id"]: o for o in self.layout["objects"]}
        self.robots = {r["id"]: r for r in self.layout["robots"]}
        self.profiles = profiles
        for uid, robot in self.robots.items():
            plugin = load_plugin(profiles[robot["type"]]["implementation"]["controller"])
            bindings = robot.get("workspace", {}).get("bindings", {})
            if bindings.keys() != plugin.binding_roles.keys():
                raise ValueError(f"{uid} requires exactly these fixture bindings: {sorted(plugin.binding_roles)}")
            for key, role in plugin.binding_roles.items():
                value = bindings[key]
                if isinstance(value, list) != role.endswith("[]"):
                    raise ValueError(f"{uid} expected {role} for binding {key}")
                refs = value if isinstance(value, list) else [value]
                if any(role.removesuffix("[]") not in self.objects[ref]["roles"] for ref in refs):
                    raise ValueError(f"{uid} binding {key} requires {role}")
        resolved = json.dumps(self.resolved(), ensure_ascii=False, sort_keys=True, allow_nan=False)
        self.digest = hashlib.sha256(resolved.encode()).hexdigest()

    def resolved(self):
        return {"layout": self.layout, "profiles": self.profiles}

    def by_role(self, role: str) -> list[str]:
        return [k for k, obj in self.objects.items() if role in obj["roles"]]

    def og_config(self):
        result = {k: self.layout[k] for k in ("render", "task")}
        result["env"] = self.layout["environment"]
        result["scene"] = self.layout["scene"]["simulation"]
        result["objects"] = [dict(obj["simulation"], name=k) for k, obj in self.objects.items()]
        for spec in result["objects"]:
            if "usd_path" in spec and not Path(spec["usd_path"]).is_absolute():
                spec["usd_path"] = str((ROOT / spec["usd_path"]).resolve())
        result["robots"] = [
            dict(self.profiles[r["type"]]["simulation"], name=k,
                 position=r["position"], orientation=r["orientation"])
            for k, r in self.robots.items()
        ]
        # OG mutates nested controller dictionaries during object creation.
        return {k: [deepcopy(row) for row in v] if isinstance(v, list) else deepcopy(v)
                for k, v in result.items()}

    def context(self, snapshot: dict) -> dict:
        """Project only the baseline input. A missing live fact never falls back to the initial pose."""
        live = {obj["id"]: obj for obj in snapshot.get("objects", [])}
        objects = []
        for uid, obj in self.objects.items():
            current = live.get(uid, {})
            spec = obj["simulation"]
            dimensions = current.get("aabb_extent_m")
            origin = "simulation.aabb" if dimensions is not None else None
            if dimensions is None and "bounding_box" in spec:
                dimensions, origin = spec["bounding_box"], "config.bounding_box"
            if (dimensions is None and spec.get("primitive_type") == "Cube"
                    and isinstance(spec.get("scale"), list) and "size" in spec):
                dimensions = [v * spec["size"] for v in spec["scale"]]
                origin = "config.cube"
            view = {k: obj[k] for k in ("id", "name", "roles")}
            view.update(category=current.get("category", spec.get("category")),
                        dimensions_m=dimensions, dimensions_source=origin,
                        fixed_base=spec.get("fixed_base"))
            for key in ("position_m", "orientation_xyzw", "aabb_center_m", "on", "inside", "held_by"):
                view[key] = current.get(key)
            # Never expose inspection colors, raw joint diagnostics or evaluator fields.
            objects.append(view)
        robots, types = [], {}
        for uid, robot in self.robots.items():
            kind = robot["type"]
            profile = self.profiles[kind]
            tools = function_tools(self, kind, robot_id=uid)
            skills = [tool["function"]["name"] for tool in tools]
            model = types.setdefault(kind, {"description": profile["description"],
                                           "limitations": profile["limitations"], "skills": {}})
            model["skills"].update({name: profile["skills"][name] for name in skills})
            current = snapshot.get("robots", {}).get(uid, {})
            state = {key: current.get(key) for key in ("position_m", "orientation_xyzw", "yaw_rad", "busy")}
            for key in ("gripper_open", "held_object", "retracted", "braked"):
                if key in current:
                    state[key] = current[key]
            robots.append({**{k: robot[k] for k in ("id", "type", "workspace") if k in robot},
                           "state": state, "skills": skills})
        return deepcopy({
            "scene": {"id": self.id, "objects": objects,
                      "source": {"static": "config", "poses_and_relations": "simulation",
                                 "tick": snapshot.get("tick"), "frame": "world", "missing": "unknown"}},
            "robots": robots, "robot_types": types,
        })


def load_scene(path: str | Path = DEFAULT_SCENE, *, types: Path = TYPES) -> SceneCatalog:
    layout = Layout.model_validate(read_yaml(Path(path)))
    profiles = {}
    for kind in sorted({robot.type for robot in layout.robots}):
        base = types / kind
        raw = read_yaml(base / "robot.yaml")
        skills = read_yaml(base / "skills.yaml")
        if skills.pop("robot_type", kind) != kind or raw.get("type") != kind:
            raise ValueError(f"Mismatched type in {base}")
        profile = Profile.model_validate({**raw, **skills})
        controller = profile.implementation.get("controller")
        if not controller:
            raise ValueError(f"Missing controller in {base}")
        # Older profiles used a redundant model-specific agent identifier.
        if profile.implementation.get("agent", "vlm") not in ("vlm", f"{controller}_vlm"):
            raise ValueError(f"Incompatible agent for {controller} in {base}")
        validate_skills(profile.skills, controller)
        profiles[kind] = profile.model_dump()
    return SceneCatalog(layout, profiles)
