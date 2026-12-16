"""Construction is the only place that knows the concrete protocols."""
from pathlib import Path

import httpx

from . import Adapter
from .simulated import SimulatedAdapter
from .stretch import StretchAdapter
from ..models import Fleet


def connect(fleet: Fleet, client: httpx.AsyncClient, root: Path) -> dict[str, Adapter]:
    agents = {}
    for instance in fleet.robots:
        robot = instance.model_copy()
        if robot.evidence_dir:
            robot.evidence_dir = str((root / robot.evidence_dir).resolve())
        kind = fleet.models[robot.model].adapter
        if kind == "stretch":
            agents[robot.id] = StretchAdapter(robot, client)
        elif kind == "simulated" and fleet.simulated_scene is not None:
            agents[robot.id] = SimulatedAdapter(fleet.simulated_scene)
        else:
            raise ValueError(f"适配器未注册或缺少场景配置 {kind}")
    return agents
