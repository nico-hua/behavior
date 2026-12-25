"""CPU regressions for pan / tilt setpoints in the normal Stretch action vector."""
import math
import unittest

from tests.stretch_fixture import GRIPPER_VIEW_DEG, make_adapter, torch


class LookControlTests(unittest.TestCase):
    def setUp(self):
        self.pos = torch.zeros(14)
        self.vel = torch.zeros(14)
        self.adapter = make_adapter(joints=self.pos)
        self.adapter.robot.get_joint_velocities = lambda: self.vel
        self.camera = self.adapter.head_idx
        self.control = self.adapter.ctrl

    def test_restore_all_control_targets_for_fleet_reset(self):
        adapter = self.adapter
        state = adapter.capture_controls()
        adapter.head_target = torch.ones(2)
        adapter.q = torch.ones_like(adapter.q)
        adapter.grip = -1.
        self.assertFalse(adapter.controls_idle())
        adapter.grip = 1.
        adapter.command(.1, 0.)
        self.assertFalse(adapter.controls_idle())
        adapter.restore_controls(state)
        self.assertTrue(adapter.controls_idle())
        torch.testing.assert_close(adapter.q, torch.zeros_like(adapter.q))
        torch.testing.assert_close(adapter.head_target, torch.zeros(2))

    def perform(self, request, skill="look"):
        actions = self.adapter.execute_skill(skill, request)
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
        result = self.perform({}, skill="look_at_gripper")
        for axis, expected in GRIPPER_VIEW_DEG.items():
            self.assertAlmostEqual(result[axis], expected, places=3)
            self.assertAlmostEqual(result["target_" + axis], expected, places=3)

    def test_stuck_axis_times_out_and_holds_measured_pose(self):
        with self.assertRaises(TimeoutError):
            list(self.adapter.execute_skill("look", {"pan_deg": 25.}))
        torch.testing.assert_close(self.adapter.command()[self.control["camera"]], self.pos[self.camera])

    def test_stable_positions_with_noisy_instantaneous_velocity(self):
        self.adapter.robot.get_joint_velocities = lambda: torch.ones(14) * .12
        self.perform({"pan_deg": -90., "tilt_deg": -65.})

    def test_oscillation_within_absolute_tolerance_does_not_pass(self):
        steps = self.adapter.execute_skill("look", {"pan_deg": 0.})
        with self.assertRaises(TimeoutError):
            for i, _ in enumerate(steps):
                self.pos[8] = math.radians(.7 if i % 2 else -.7)

    def test_extreme_to_extreme_completes_within_executor_budget(self):
        self.perform({"pan_deg": math.degrees(-3.9), "tilt_deg": math.degrees(.79)})
        target = self.perform({"pan_deg": math.degrees(1.5), "tilt_deg": math.degrees(-1.53)})
        self.assertAlmostEqual(target["pan_deg"], math.degrees(1.5), places=3)
        self.assertAlmostEqual(target["tilt_deg"], math.degrees(-1.53), places=3)
