"""Shared contract for model tool schemas and simulator command admission."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .plugin import CLIENT_TOOLS, load_plugin

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Parameter(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    description: _Text
    required: bool


class _ObjectRef(_Parameter):
    type: Literal["object_ref"]
    role: Literal["graspable", "navigation_station", "surface", "container"]


class _Number(_Parameter):
    type: Literal["number"]
    minimum: float
    maximum: float
    min_abs: float = Field(default=0, ge=0)


class _Skill(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    description: _Text
    parameters: dict[str, _ObjectRef | _Number]
    min_parameters: int = Field(default=0, ge=0)
    read_only: bool = False


def validate_skills(skills: dict, controller: str) -> None:
    """Check each configured skill against the selected driver's commands."""
    commands = {**CLIENT_TOOLS, **load_plugin(controller).tools}
    if not isinstance(skills, dict) or not skills:
        raise ValueError(f"{controller} 需要至少一个可用技能")
    for name, raw in skills.items():
        if name not in commands:
            raise ValueError(f"{controller} 不支持技能 {name}")
        skill = _Skill.model_validate(raw)
        signature = {k: p.role if isinstance(p, _ObjectRef) else "number"
                     for k, p in skill.parameters.items()}
        command = commands[name]
        if signature != command.parameters or skill.min_parameters != command.min_parameters:
            raise ValueError(f"{name} 参数名称、角色或数量不符合控制器定义")
        for key, param in skill.parameters.items():
            if param.required != (key not in command.optional):
                raise ValueError(f"{name} 必填参数声明错误")
            if isinstance(param, _Number) and (param.minimum > param.maximum or (
                    param.min_abs and not param.minimum <= -param.min_abs < param.min_abs <= param.maximum)):
                raise ValueError(f"{name} 数值范围错误")


def _schema(scene, spec, robot_id):
    """Resolve scene roles at runtime. A missing required role disables the skill."""
    workspace = scene.robots[robot_id].get("workspace") if robot_id is not None else None
    bound = {}
    if workspace and workspace.get("bindings"):
        profile = scene.profiles[scene.robots[robot_id]["type"]]
        plugin = load_plugin(profile["implementation"]["controller"])
        for key, role in plugin.binding_roles.items():
            value = workspace["bindings"][key]
            bound.setdefault(role.removesuffix("[]"), set()).update(value if isinstance(value, list) else [value])
    properties, required = {}, []
    for name, param in spec["parameters"].items():
        if param["required"]:
            required.append(name)
        field = {"description": param["description"]}
        if param["type"] == "object_ref":
            ids = scene.by_role(param["role"])
            if param["role"] in {"navigation_station", "container"} and param["role"] in bound:
                ids = [uid for uid in ids if uid in bound[param["role"]]]
            elif workspace and param["role"] in ("surface", "navigation_station"):
                # Stations that are not surfaces (e.g. bins) remain available.
                ids = [uid for uid in ids if "surface" not in scene.objects[uid]["roles"]
                       or uid in workspace["reachable_surfaces"]]
            if not ids:
                if param["required"]:
                    return None
                continue
            field.update(type="string", enum=ids)
        elif param["type"] == "number":
            low, high = param["minimum"], param["maximum"]
            field["type"] = "number"
            if "min_abs" in param:
                bound = param["min_abs"]
                field["anyOf"] = [{"minimum": low, "maximum": -bound},
                                  {"minimum": bound, "maximum": high}]
            else:
                field.update(minimum=low, maximum=high)
        else:
            raise ValueError(f"不支持的技能参数类型 {param['type']}")
        properties[name] = field
    if len(properties) < spec.get("min_parameters", 0):
        return None
    schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
    if spec.get("min_parameters"):
        schema["minProperties"] = spec["min_parameters"]
    return schema


def function_tools(scene, robot_type, *, robot_id=None):
    """Build a fresh OpenAI tool list without modifying the shared profile."""
    return [
        {"type": "function", "function": {"name": skill, "description": spec["description"], "parameters": schema}}
        for skill, spec in scene.profiles[robot_type]["skills"].items()
        if (schema := _schema(scene, spec, robot_id)) is not None
    ]


def validate_arguments(scene, robot_type, skill, args, *, robot_id=None):
    """Validate the exact same schema on either side of the simulator boundary."""
    if not isinstance(skill, str) or not isinstance(args, dict):
        raise ValueError("技能名应为字符串，参数应为对象")
    spec = scene.profiles[robot_type]["skills"].get(skill)
    schema = _schema(scene, spec, robot_id) if spec is not None else None
    if schema is None:
        raise ValueError(f"当前场景或机器人不支持 {skill}")
    if (set(args) - schema["properties"].keys() or set(schema["required"]) - args.keys()
            or len(args) < schema.get("minProperties", 0)):
        raise ValueError(f"{skill} 参数名称或数量与定义不符")
    for key, value in args.items():
        field = schema["properties"][key]
        if field["type"] == "string":
            if not isinstance(value, str) or value not in field["enum"]:
                raise ValueError(f"{key} 必须是 {', '.join(field['enum'])} 中的物体 ID")
        elif type(value) not in (int, float) or not any(
                r["minimum"] <= value <= r["maximum"] for r in field.get("anyOf", (field,))):
            raise ValueError(f"{key} 数值类型或范围错误")
    return args


def validate_action(scene, robot_type, skill, args, *, robot_id=None):
    """Only adapter-backed tools may enter the physical action queue."""
    if not isinstance(skill, str) or skill in CLIENT_TOOLS:
        raise ValueError(f"非仿真动作 {skill}")
    return validate_arguments(scene, robot_type, skill, args, robot_id=robot_id)
