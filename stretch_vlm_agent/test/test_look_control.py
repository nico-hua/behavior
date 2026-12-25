"""CPU regressions for pan / tilt setpoints in the normal Stretch action vector."""
import importlib.util
import math
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import torch


class LookControlTests(unittest.TestCase):
    def setUp(self):
        og = ModuleType("omnigibson")
        og.Environment = object
        modules = {"omnigibson": og,
                   "omnigibson.controllers.controller_base": SimpleNamespace(IsGraspingState=object)}
        spec = importlib.util.spec_from_file_location("_adapter_for_look_test", Path(__file__).resolve().parents[1] / "robot" / "adapter.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        self.module = module
        self.pos = torch.zeros(14)
        self.vel = torch.zeros(14)
        self.camera = torch.tensor([8, 9])
        self.control = {"base": [0, 1], "camera": [2, 3], "arm_0": list(range(4, 12)), "gripper_0": [12]}
        robot = SimpleNamespace(name="robot_1", default_arm="0", arm_control_idx={"0": list(range(8))},
                                gripper_control_idx={"0": [12, 13]}, camera_control_idx=self.camera,
                                controller_action_idx=self.control, action_dim=13,
                                get_joint_positions=lambda: self.pos, get_joint_velocities=lambda: self.vel)
        env = SimpleNamespace(robots=[robot], scene=SimpleNamespace(object_registry=lambda kind, name: name))
        self.adapter = module.StretchAdapter(env)

    def perform(self, request, skill="look"):
        actions = self.adapter.actions(skill, target=request)
        for _ in range(600):
            try:
                action = next(actions)
            except StopIteration as done:
                return done.value
            self.assertEqual(action[self.control["base"]].tolist(), [0., 0.])
            torch.testing.assert_close(action[self.control["arm_0"]], self.adapter.q)
            self.assertEqual(action[self.control["gripper_0"]].item(), self.adapter.grip)
            current = action[self.control["camera"]]
            self.vel[self.camera] = (current - self.pos[self.camera]) * 30.
            self.pos[self.camera] = current
        self.fail("look did not converge")

    def test_absolute_targets_hold_in_idle_and_partial_axis_commands(self):
        both = self.perform({"pan_deg": -37., "tilt_deg": -28.})
        self.assertAlmostEqual(both["pan_deg"], -37., places=3)
        self.assertAlmostEqual(both["tilt_deg"], -28., places=3)
        partial = self.perform({"tilt_deg": 15.})
        self.assertAlmostEqual(partial["pan_deg"], -37., places=3)
        self.assertAlmostEqual(partial["tilt_deg"], 15., places=3)
        idle = self.adapter.command()
        torch.testing.assert_close(idle[self.control["camera"]], torch.deg2rad(torch.tensor([-37., 15.])))

    def test_gripper_view_sets_both_axes_after_a_look_elsewhere(self):
        self.perform({"pan_deg": 40., "tilt_deg": 15.})
        result = self.perform(None, skill="look_at_gripper")
        for axis, expected in self.module.GRIPPER_VIEW_DEG.items():
            self.assertAlmostEqual(result[axis], expected, places=3)
            self.assertAlmostEqual(result["target_" + axis], expected, places=3)

    def test_stuck_axis_times_out_and_holds_measured_pose(self):
        with self.assertRaises(TimeoutError):
            list(self.adapter.actions("look", target={"pan_deg": 25.}))
        torch.testing.assert_close(self.adapter.command()[self.control["camera"]], self.pos[self.camera])

    def test_stable_positions_with_noisy_instantaneous_velocity(self):
        self.adapter.robot.get_joint_velocities = lambda: torch.ones(14) * .12
        self.perform({"pan_deg": -90., "tilt_deg": -65.})

    def test_oscillation_within_absolute_tolerance_does_not_pass(self):
        steps = self.adapter.actions("look", target={"pan_deg": 0.})
        with self.assertRaises(TimeoutError):
            for i, _ in enumerate(steps):
                self.pos[8] = math.radians(.7 if i % 2 else -.7)

    def test_extreme_to_extreme_completes_within_executor_budget(self):
        self.perform({"pan_deg": math.degrees(-3.9), "tilt_deg": math.degrees(.79)})
        target = self.perform({"pan_deg": math.degrees(1.5), "tilt_deg": math.degrees(-1.53)})
        self.assertAlmostEqual(target["pan_deg"], math.degrees(1.5), places=3)
        self.assertAlmostEqual(target["tilt_deg"], math.degrees(-1.53), places=3)
