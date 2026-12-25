"""Stretch commands. Keep simulator imports out of the controller process."""
from pathlib import Path

from robot_agent.plugin import NAVIGATE, PICK, PLACE_ON, RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .robot.adapter import StretchAdapter
    return StretchAdapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).parent / "agent/prompts/assigned.md",
    create_adapter=create_adapter,
    tools={
        "look_at_gripper": ToolSpec(),
        "look": ToolSpec({"pan_deg": "number", "tilt_deg": "number"},
                         optional=("pan_deg", "tilt_deg"), min_parameters=1),
        "move_base": ToolSpec({"distance_m": "number"}),
        "rotate_base": ToolSpec({"angle_deg": "number"}),
        "navigate": NAVIGATE,
        "pick": PICK,
        "place_on": PLACE_ON,
        "place_in": ToolSpec({"object": "graspable", "target": "container"}),
        "release": ToolSpec(),
    },
    feedback_fields=("pan_deg", "tilt_deg", "target_pan_deg", "target_tilt_deg",
                     "actual_distance_m", "actual_angle_deg", "base_xy_yaw", "controller_result",
                     "held_object", "gripper_open", "retracted", "placed_on"),
)
