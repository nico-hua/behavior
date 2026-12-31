"""Exercise Stretch with CPU tensors, without installing a fake adapter in sys.modules."""
from importlib.util import find_spec, module_from_spec
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from behavior_runtime.config import load_scene

try:
    import numpy as np
    import torch
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "torch"}:
        raise
    raise unittest.SkipTest("Stretch control tests require NumPy and PyTorch") from exc


def _load_adapter():
    spec = find_spec("robot_agents.stretch_vlm_agent.robot.adapter")
    module = module_from_spec(spec)
    states = SimpleNamespace(TRUE=True, FALSE=False, UNKNOWN=None)
    controller = SimpleNamespace(IsGraspingState=states)
    with patch.dict(sys.modules, {"omnigibson.controllers.controller_base": controller}):
        spec.loader.exec_module(module)
    return module


_adapter = _load_adapter()
GRIPPER_VIEW_DEG = _adapter.GRIPPER_VIEW_DEG


def make_adapter(*, joints=None, objects=None, scene=None):
    """Model the joint and action indices of a Stretch in a real scene catalog."""
    if joints is None:
        joints = torch.zeros(14)
    scene = scene or load_scene()
    objects = objects or {}
    rid = next(name for name, spec in scene.robots.items() if spec["type"] == "stretch")
    robot = SimpleNamespace(
        name=rid, default_arm="0", arm_control_idx={"0": list(range(8))},
        gripper_control_idx={"0": [12, 13]}, camera_control_idx=[8, 9],
        controller_action_idx={"base": [0, 1], "camera": [2, 3], "arm_0": list(range(4, 12)), "gripper_0": [12]},
        action_dim=13, get_joint_positions=lambda: joints,
        get_joint_velocities=lambda: torch.zeros_like(joints), finger_links={"0": []},
    )
    env = SimpleNamespace(scene=SimpleNamespace(object_registry=lambda kind, name: objects.get(name)))
    return _adapter.StretchAdapter(env, robot, scene)
