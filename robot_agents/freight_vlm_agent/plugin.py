"""Freight skill signatures. No simulator imports in the planning process."""
from pathlib import Path

from robot_agent.plugin import NAVIGATE, RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .robot.adapter import FreightAdapter
    return FreightAdapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).parent / "agent/prompts/assigned.md",
    create_adapter=create_adapter,
    tools={"navigate": NAVIGATE, "dock": NAVIGATE, "undock": ToolSpec(),
           "get_cargo_state": ToolSpec(), "transport": NAVIGATE, "return_home": ToolSpec()},
    binding_roles={"tray": "surface", "stations": "navigation_station[]"},
    feedback_fields=("dock", "braked", "cargo", "loaded", "offset_m", "tilt_deg"),
)
