"""Lightweight type declarations shared by scene validation, workers and simulation."""
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import import_module
from pathlib import Path
import re
from typing import Callable


@dataclass(frozen=True)
class ToolSpec:
    """Parameter names map to a scene role or 'number'. Bounds come from skills.yaml."""
    parameters: dict[str, str] = field(default_factory=dict)
    optional: tuple[str, ...] = ()
    min_parameters: int = 0


@dataclass(frozen=True)
class RobotPlugin:
    prompt: Path
    tools: dict[str, ToolSpec]
    create_adapter: Callable
    feedback_fields: tuple[str, ...] = ()
    # Map adapter fixture names to an object role. A [] suffix denotes one or more IDs.
    binding_roles: dict[str, str] = field(default_factory=dict)


# These tools run in the agent, without submitting simulator actions.
CLIENT_TOOLS = {"observe": ToolSpec(), "get_robot_pose": ToolSpec()}
REPORT_TOOL = "report_task_result"

# Workspace checks, station reservations and delivery verification rely on
# these argument names. Other actions are entirely defined by each plugin.
PICK = ToolSpec({"target": "graspable"})
PLACE_ON = ToolSpec({"object": "graspable", "target": "surface"})
NAVIGATE = ToolSpec({"target": "navigation_station"})
_FLEET_ACTIONS = {"pick": PICK, "place_on": PLACE_ON, "navigate": NAVIGATE}


@lru_cache(maxsize=None)
def load_plugin(controller: str) -> RobotPlugin:
    """Resolve a trusted project plugin without importing any physics dependencies."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", controller):
        raise ValueError(f"Invalid controller name: {controller}")
    package = f"robot_agents.{controller}_vlm_agent"
    module = f"{package}.plugin"
    try:
        plugin = getattr(import_module(module), "PLUGIN", None)
    except ModuleNotFoundError as exc:
        if exc.name not in (package, module):
            raise
        raise ValueError(f"Missing robot plugin {module}") from exc
    if not isinstance(plugin, RobotPlugin) or not callable(plugin.create_adapter):
        raise ValueError(f"{module} must export a RobotPlugin named PLUGIN")
    if not plugin.prompt.is_file() or not plugin.prompt.read_text(encoding="utf-8").strip():
        raise ValueError(f"Missing or empty robot prompt: {plugin.prompt}")
    for name, spec in plugin.tools.items():
        if name in CLIENT_TOOLS or name == REPORT_TOOL:
            raise ValueError(f"Reserved tool name: {name}")
        if name in _FLEET_ACTIONS and spec != _FLEET_ACTIONS[name]:
            raise ValueError(f"Invalid fleet action signature: {module}.{name} requires {_FLEET_ACTIONS[name]}")
        if (not isinstance(spec, ToolSpec) or {"skill", "context"} & spec.parameters.keys()
                or not set(spec.optional) <= spec.parameters.keys()
                or not 0 <= spec.min_parameters <= len(spec.parameters)):
            raise ValueError(f"Invalid tool specification: {module}.{name}")
    return plugin
