"""Franka Panda commands. Import Panda IK and OmniGibson only during simulation."""
from pathlib import Path

from robot_agent.plugin import PICK, PLACE_ON, RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .robot.adapter import FrankaAdapter
    return FrankaAdapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).parent / "agent/prompts/assigned.md",
    create_adapter=create_adapter,
    tools={
        "get_gripper_state": ToolSpec(),
        "look_at": ToolSpec({"target": "surface"}),
        "pick": PICK,
        "place_on": PLACE_ON,
        "release": ToolSpec(),
        "retract": ToolSpec(),
    },
    feedback_fields=("held_object", "gripper_open", "retracted", "placed_on", "controller_result"),
)
