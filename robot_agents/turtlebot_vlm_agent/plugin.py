from pathlib import Path

from robot_agent.plugin import NAVIGATE, RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .adapter import TurtleBotAdapter
    return TurtleBotAdapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).with_name("assigned.md"),
    tools={"navigate": NAVIGATE, "rotate_base": ToolSpec({"angle_deg": "number"}),
           "inspect_sign": ToolSpec(), "return_home": ToolSpec()},
    create_adapter=create_adapter,
    binding_roles={"inspection_station": "navigation_station", "sign": "observable"},
    feedback_fields=("sign", "reading", "sample_step", "confidence", "parked"),
)
