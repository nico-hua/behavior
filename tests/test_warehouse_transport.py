"""Warehouse handoff order, motion limits and load-loss interlocks without Kit."""
import unittest

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from behavior_runtime.coordination import ReleaseCheck, validate_checkpoints
from behavior_runtime.placement import validate_placements
from central_planner.models import Plan
from robot_agents.freight_vlm_agent.robot.adapter import FreightAdapter
from robot_agents.freight_vlm_agent.robot.drive import MAX_ACCELERATION, drive_command
from robot_agent.skills import function_tools, validate_action


class WarehouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = load_scene(ROOT / "configs/scenes/warehouse_transport.yaml")

    def test_station_actions_and_real_mobile_surface(self):
        scene = self.scene
        self.assertFalse(scene.objects["freight_1_tray"]["simulation"]["fixed_base"])
        tools = {tool["function"]["name"] for tool in function_tools(scene, "freight", robot_id="freight_1")}
        self.assertTrue({"dock", "undock", "transport", "return_home", "get_cargo_state"} <= tools)
        self.assertFalse({"pick", "place_on"} & tools)
        validate_action(scene, "freight", "transport", {"target": "dock_b"}, robot_id="freight_1")
        with self.assertRaises(ValueError):
            validate_action(scene, "freight", "transport", {"target": "shipping_table"}, robot_id="freight_1")

    def test_dependencies_include_non_placement_steps(self):
        tasks = [{"id": k, "robot_id": rule.robot, "description": k, "depends_on": rule.after,
                  "placement": rule.placement} for k, rule in self.scene.checkpoints.items()]
        plan = Plan.model_validate({"tasks": tasks})
        validate_checkpoints(self.scene, plan)
        validate_placements(self.scene, plan, {"objects": [{"id": "water_bottle", "on": ["high_shelf"]}]})
        for key in ("load", "transport", "unload", "return_home"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                nodes = [dict(n, depends_on=[]) if n["id"] == key else n for n in tasks]
                validate_checkpoints(self.scene, Plan.model_validate({"tasks": nodes}))

    def test_unload_only_after_cargo_arrives_and_stops(self):
        task = {"robot_id": "freight_1", "session": "test", "node_id": "transport"}
        check = ReleaseCheck(self.scene, task)
        robot = {"position_m": [.68, -.70, 0.], "busy": False, "dock": "dock_b", "loaded": True, "braked": True}
        state = {"session": "test", "ready": True, "robots": {"freight_1": robot},
                 "objects": [{"id": "dock_b", "position_m": [.68, -.35, .005]}]}
        with self.assertRaises(ValueError):
            check.check(state)
        check.observe({"event": "tool_result", "tool": "transport", "status": "succeeded", "action_id": "x"})
        check.check(state)
        for error in ({"position_m": [.4, -.70, 0.]}, {"dock": None}, {"loaded": False}, {"braked": False}):
            with self.subTest(error=error), self.assertRaises(ValueError):
                check.check(dict(state, robots={"freight_1": robot | error}))

    def test_bounded_acceleration_in_both_directions(self):
        for start, end in ((-.42, .68), (.68, -.42)):
            position, velocity = start, 0.
            for _ in range(500):
                speed, turn = drive_command(end-position, 0., 0., velocity, 30)
                self.assertLessEqual(abs(speed-velocity), MAX_ACCELERATION/30 + 1e-8)
                self.assertEqual(turn, 0.)
                position += speed / 30
                velocity = speed
            self.assertLess(abs(end-position), .015)
            self.assertAlmostEqual(velocity, 0.)
        with self.assertRaises(RuntimeError):
            drive_command(.6, .10, 0., .1, 30)

    def test_payload_and_mount_monitored_while_driving(self):
        adapter = FreightAdapter.__new__(FreightAdapter)
        adapter.radius, adapter.tilts = .045, {"water_bottle": 12.}
        adapter.frequency, adapter.base_cmd = 30, (0., 0.)
        adapter.base_pose = lambda: ([-.42, -.70, 0.], 0.)
        adapter.command = lambda v, w: (v, w)
        measured = {"cargo": ["water_bottle"], "offset_m": .003, "tilt_deg": .5, "mount_error_m": .001}
        for loss in ({"cargo": []}, {"offset_m": .05}, {"tilt_deg": 13.}, {"mount_error_m": .04}):
            with self.subTest(loss=loss):
                motion = adapter._drive((.68, -.70), measured["cargo"])
                self.assertGreater(next(motion)[0], 0.)
                adapter.last_state = measured | loss
                with self.assertRaises(RuntimeError):
                    next(motion)
