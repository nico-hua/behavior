"""Do not import any simulation modules when constructing a planner or worker."""
from pathlib import Path

from robot_agent.plugin import PICK, RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .robot.adapter import R1Adapter
    return R1Adapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).parent / "agent/prompts/assigned.md",
    create_adapter=create_adapter,
    tools={
        "move_base_xy": ToolSpec({"dx": "number", "dy": "number"}),
        "get_gripper_state": ToolSpec(),
        "pick": PICK,
        "place_in": ToolSpec({"object": "graspable", "target": "container"}),
        "grasp_container_bimanual": ToolSpec({"target": "container"}),
        "lift_container": ToolSpec(),
        "carry_container": ToolSpec({"target": "surface"}),
        "place_container": ToolSpec({"object": "container", "target": "surface"}),
    },
    binding_roles={"container": "container"},
    feedback_fields=("left", "right", "holding_both", "placed_on"),
)
