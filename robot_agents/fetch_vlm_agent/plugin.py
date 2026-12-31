"""Fetch worker declarations. Only the simulator imports the controller."""
from pathlib import Path

from robot_agent.plugin import NAVIGATE, PICK, PLACE_ON, RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .robot.adapter import FetchAdapter
    return FetchAdapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).parent / "agent/prompts/assigned.md",
    create_adapter=create_adapter,
    tools={"navigate": NAVIGATE, "get_cabinet_state": ToolSpec(), "open_cabinet": ToolSpec(),
           "close_cabinet": ToolSpec(), "pick_from_cabinet": PICK, "pick": PICK, "place_on": PLACE_ON},
    binding_roles={"cabinet": "observable", "cabinet_surface": "surface"},
    feedback_fields=("held_object", "placed_on", "station", "door_open", "door_closed", "door_travel_m"),
)
