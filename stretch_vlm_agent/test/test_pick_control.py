"""Drive a failed pick through the executor with measured telescoping joints."""
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import torch

from robot.executor import RobotSkillExecutor


class PickRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        og = ModuleType("omnigibson")
        og.Environment = object
        states = SimpleNamespace(TRUE=True, FALSE=False, UNKNOWN=None)
        modules = {"omnigibson": og, "omnigibson.controllers.controller_base":
                   SimpleNamespace(IsGraspingState=states)}
        spec = importlib.util.spec_from_file_location(
            "_adapter_for_pick_test", Path(__file__).resolve().parents[1] / "robot" / "adapter.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        cls.adapter_type = module.StretchAdapter

    def setUp(self):
        self.joints = torch.zeros(14)
        self.joints[0] = .45
        self.commands = []
        self.block_retraction = False
        self.wrong_object = False
        self.target_grasped = False
        self.closed = False
        obj = SimpleNamespace(aabb_center=torch.tensor([0., -.24, .60]),
                              aabb=(torch.tensor([-.03, -.27, .50]), torch.tensor([.03, -.21, .70])))
        robot = SimpleNamespace(name="robot_1", default_arm="0", arm_control_idx={"0": list(range(8))},
                                gripper_control_idx={"0": [12, 13]}, camera_control_idx=[8, 9],
                                controller_action_idx={"base": [0, 1], "camera": [2, 3],
                                                       "arm_0": list(range(4, 12)), "gripper_0": [12]},
                                action_dim=13, get_joint_positions=lambda: self.joints,
                                get_joint_velocities=lambda: torch.zeros_like(self.joints),
                                finger_links={"0": []}, is_grasping=self.is_grasping)
        env = SimpleNamespace(robots=[robot], step=self.step,
                              scene=SimpleNamespace(object_registry=lambda kind, name: obj))
        self.adapter = self.adapter_type(env)
        self.adapter.base_pose = lambda: (np.zeros(3), 0.)
        self.adapter.pinch = lambda: np.array([0., -float(self.joints[1:5].sum()), float(self.joints[0])])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.executor = RobotSkillExecutor(self.adapter, Path(directory.name) / "events.jsonl")

    def is_grasping(self, arm, candidate_obj=None):
        return self.closed and (self.target_grasped or (self.wrong_object and candidate_obj is None))

    def step(self, action):
        self.commands.append(action.clone())
        if action[12] < 0:
            self.closed = True
        positions = action[4:12].clone()
        if self.block_retraction and self.closed:
            positions[1:5] = torch.maximum(self.joints[1:5], positions[1:5])
        self.joints[:8] = positions
        self.joints[12:14] = .05 if action[12] > 0 else 0.

    def test_empty_pick_fails_after_retracting_and_opening(self):
        result = self.executor.pick("water_bottle")
        self.assertEqual(result["status"], "SKILL_FAILED")
        self.assertIn("No grasp on water_bottle", result["error_message"])
        closed = next(i for i, a in enumerate(self.commands) if a[12] < 0)
        reopened = next(i for i in range(closed + 1, len(self.commands)) if self.commands[i][12] > 0)
        self.assertGreater(float(self.commands[closed][5:9].sum()), .2)
        self.assertLess(float(self.commands[reopened - 1][5:9].sum()), .008)
        torch.testing.assert_close(self.joints[1:5], torch.zeros(4), atol=.002, rtol=0)
        self.assertEqual(self.commands[-1][12].item(), 1.)
        self.assertTrue(all(torch.count_nonzero(a[:4]) == 0 for a in self.commands))

    def test_wrong_object_is_not_released_as_an_empty_grasp(self):
        self.wrong_object = True
        result = self.executor.pick("water_bottle")
        self.assertEqual(result["status"], "SKILL_FAILED")
        self.assertTrue(self.closed)
        self.assertEqual(self.commands[-1][12].item(), -1.)
        self.assertGreater(float(self.joints[1:5].sum()), .2)

    def test_successful_pick_retracts_while_retaining_the_target(self):
        self.target_grasped = True
        result = self.executor.pick("water_bottle")
        self.assertEqual(result["status"], "SKILL_SUCCEEDED")
        self.assertEqual(result["api_result"]["controller_result"], "lift_and_retract_completed")
        self.assertEqual(self.commands[-1][12].item(), -1.)

    def test_cancel_during_recovery_holds_pose_and_stops_the_sequence(self):
        self.executor.cancel_requested = lambda: self.closed and self.joints[0].item() > .61
        result = self.executor.pick("water_bottle")
        self.assertEqual(result["status"], "SKILL_CANCELLED")
        self.assertEqual(self.commands[-1][12].item(), -1.)
        self.assertGreater(float(self.joints[1:5].sum()), .2)
        torch.testing.assert_close(self.adapter.q, self.joints[:8])

    def test_obstructed_retraction_reports_the_recovery_problem(self):
        self.block_retraction = True
        result = self.executor.pick("water_bottle")
        self.assertIn(result["status"], ("SKILL_FAILED", "SKILL_TIMEOUT"))
        self.assertIn("No grasp on water_bottle", result["error_message"])
        self.assertRegex(result["error_message"].lower(), r"retract|withdraw|recover|stow")
        self.assertGreater(float(self.joints[1:5].sum()), .2)
        self.assertEqual(self.commands[-1][12].item(), -1.)
        torch.testing.assert_close(self.adapter.q[1:5], self.joints[1:5])
