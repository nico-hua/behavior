"""Exercise Stretch base control and validated fleet commands."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from tests.stretch_fixture import make_adapter, np, torch


class BaseControlTests(unittest.TestCase):
    def setUp(self):
        self.position = np.array([1., 2., 0.])
        self.yaw = math.radians(179.)
        self.commands = []
        self.adapter = make_adapter()
        self.adapter.base_pose = lambda: (self.position.copy(), self.yaw)
        self.adapter.command = self.command
        self.adapter.phase_at = lambda _: None

    def command(self, speed=0., angular=0.):
        self.adapter.base_cmd = (speed, angular)
        return speed, angular

    def test_proximity_guard_gets_world_frame_commanded_velocity(self):
        self.command(-.2, .1)
        np.testing.assert_allclose(self.adapter.base_velocity_xy(math.pi / 2), (0., -.2), atol=1e-8)

    def test_dispatches_placement_arguments(self):
        with patch.object(self.adapter, "place", return_value=()) as place:
            for skill, inside in (("place_on", False), ("place_in", True)):
                with self.subTest(skill=skill):
                    list(self.adapter.execute_skill(skill, {"object": "item", "target": "station"}))
                    place.assert_called_with("item", "station", inside=inside)

    def test_navigation_uses_only_configured_stations_and_approach(self):
        scene = load_scene(ROOT / "configs/scenes/high_shelf_transfer.yaml")
        scene.objects["handoff_table"]["approach"] = {"offset_xy": [.3, -.4], "yaw_deg": 90.}
        station = SimpleNamespace(aabb_center=torch.tensor([1., 2., .5]))
        adapter = make_adapter(scene=scene, objects={"handoff_table": station})
        self.assertEqual(adapter.robot_id, "stretch_1")
        adapter.base_pose = lambda: (np.zeros(3), 0.)
        adapter.pinch = lambda: np.array([.1, 0., .45])
        adapter.env.scene.trav_map = SimpleNamespace(
            get_shortest_path=lambda floor, start, end, entire_path: (torch.stack([start, end]), 2.0))
        adapter.phase_at = lambda _: None
        with self.assertRaisesRegex(ValueError, "navigation station"):
            next(adapter.execute_skill("navigate", {"target": "high_shelf"}))
        with patch.object(adapter, "drive", return_value=()) as drive, \
                patch.object(adapter, "orient", return_value=()) as orient:
            list(adapter.execute_skill("navigate", {"target": "handoff_table"}))
        np.testing.assert_allclose(drive.call_args.args[0], [1.3, 1.5])
        self.assertTrue(drive.call_args.kwargs["final"])
        orient.assert_called_once_with(math.pi / 2)

    def test_cancellation_holds_measured_head_and_arm_without_releasing_gripper(self):
        joints = torch.tensor([.25, .1, -.3, .42])
        self.adapter.robot = SimpleNamespace(get_joint_positions=lambda: joints)
        self.adapter.arm_idx, self.adapter.head_idx = [0, 1], [2, 3]
        self.adapter.q = self.adapter.head_target = torch.zeros(2)
        self.adapter.grip = -1.
        self.assertEqual(self.adapter.hold_command(), (0., 0.))
        joints.zero_()
        torch.testing.assert_close(self.adapter.q, torch.tensor([.25, .1]))
        torch.testing.assert_close(self.adapter.head_target, torch.tensor([-.3, .42]))
        self.assertEqual(self.adapter.grip, -1.)

    def integrate(self, speed, angular):
        self.position[:2] += speed / 30 * np.array([math.cos(self.yaw), math.sin(self.yaw)])
        yaw = self.yaw + angular / 30
        self.yaw = math.atan2(math.sin(yaw), math.cos(yaw))

    def perform(self, skill, target, step=None):
        motion = self.adapter.execute_skill(skill, target)
        for _ in range(600):
            try:
                speed, angular = next(motion)
            except StopIteration as finish:
                return finish.value
            self.commands.append((speed, angular))
            (step or self.integrate)(speed, angular)
        self.fail("relative motion exceeded the executor step budget")

    def test_signed_distance_uses_initial_forward_axis(self):
        for distance in (.20, -.20, .10, -.10):
            with self.subTest(distance=distance):
                start = self.position.copy()
                yaw = self.yaw
                res = self.perform("move_base", {"distance_m": distance})
                displacement = self.position[:2] - start[:2]
                along = displacement @ [math.cos(yaw), math.sin(yaw)]
                self.assertAlmostEqual(along, distance, delta=.003)
                self.assertAlmostEqual(along, res["actual_distance_m"])
                np.testing.assert_allclose(res["base_xy_yaw"], [*self.position[:2], self.yaw])
                self.assertEqual(self.commands[-1], (0., 0.))

    def test_signed_turns_cross_wrap_and_leave_position_in_place(self):
        for angle in (5., -5., 10., -10., 30., -30.):
            with self.subTest(angle=angle):
                start = self.position.copy()
                yaw = self.yaw
                res = self.perform("rotate_base", {"angle_deg": angle})
                delta = math.degrees(math.atan2(math.sin(self.yaw - yaw), math.cos(self.yaw - yaw)))
                self.assertAlmostEqual(delta, angle, delta=.55)
                self.assertAlmostEqual(delta, res["actual_angle_deg"])
                np.testing.assert_allclose(self.position, start)
                np.testing.assert_allclose(res["base_xy_yaw"], [*self.position[:2], self.yaw])
                self.assertEqual(self.commands[-1], (0., 0.))

    def test_minimum_turn_can_break_static_friction_after_changing_direction(self):
        last_direction = 0

        def sticky_wheels(speed, angular):
            nonlocal last_direction
            direction = int(np.sign(angular))
            if direction != last_direction and abs(angular) < .72:
                last_direction = 0
                return
            last_direction = direction
            self.integrate(speed, angular)

        for degrees in (5, -5):
            result = self.perform("rotate_base", {"angle_deg": degrees}, step=sticky_wheels)
            self.assertAlmostEqual(result["actual_angle_deg"], degrees, delta=.5)
            self.assertEqual(self.commands[-1], (0., 0.))

    def test_stuck_motion_stops_and_reports_failure(self):
        for skill, args in (("move_base", {"distance_m": .1}), ("rotate_base", {"angle_deg": 10.})):
            with self.subTest(skill=skill), self.assertRaises(TimeoutError):
                self.perform(skill, args, step=lambda *_: None)
            self.assertEqual(self.commands[-1], (0., 0.))

    def test_drift_during_braking_is_corrected_before_success(self):
        slid = False
        def step(speed, angular):
            nonlocal slid
            if speed == 0. and not slid:
                # Slide 1 cm beyond the stop point under the first brake command.
                self.integrate(.30, 0.)
                slid = True
            else:
                self.integrate(speed, angular)
        result = self.perform("move_base", {"distance_m": .1}, step=step)
        self.assertTrue(slid)
        self.assertTrue(any(speed < 0. for speed, _ in self.commands))
        self.assertAlmostEqual(result["actual_distance_m"], .1, delta=.003)

    def test_rejects_lateral_drift(self):
        def skid(speed, angular):
            self.integrate(speed, angular)
            if speed:
                self.position[1] += .025
        with self.assertRaises(RuntimeError):
            self.perform("move_base", {"distance_m": .1}, step=skid)
        self.assertEqual(self.commands[-1], (0., 0.))
