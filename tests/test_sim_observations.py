"""Public scene observations and configured camera views without starting Kit."""
import io
import math
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from behavior_runtime.config import load_scene
from behavior_runtime.sim.camera_observation import RobotCameras
from behavior_runtime.sim.overview import OverviewWriter
from behavior_runtime.sim.scene_observation import robot_pose, world_objects
from robot_agents.turtlebot_vlm_agent.vision import classify


class SceneObservationTests(unittest.TestCase):
    def test_container_geometry_ignores_robot_roster_and_item_name(self):
        from behavior_runtime.sim.scene_observation import contains
        item = SimpleNamespace(name="unlisted_item", aabb_center=[.15, .01, .01], aabb_extent=[.02]*3)
        box = SimpleNamespace(get_position_orientation=lambda: ([0]*3, [0, 0, 0, 1]))
        config = {"usd_path": "robot_agents/r1_vlm_agent/assets/blue_tote.usda"}
        self.assertTrue(contains(item, box, config, None))
        item.aabb_center[0] = .31
        self.assertFalse(contains(item, box, config, None))

    def test_pose_and_heading_are_live_and_world_framed(self):
        body = SimpleNamespace(name="unit", get_position_orientation=Mock())
        body.get_position_orientation.return_value = ([1., 2., 0.], [0., 0., math.sqrt(.5), math.sqrt(.5)])
        pose = robot_pose(body)
        body.get_position_orientation.assert_called_once_with(frame="world")
        self.assertEqual(pose["position_m"], [1., 2., 0.])
        self.assertAlmostEqual(pose["yaw_rad"], math.pi / 2)
        body.get_position_orientation.return_value = ([2., 3., 0.], [0., 0., 0., 1.])
        self.assertEqual(robot_pose(body)["position_m"], [2., 3., 0.])

    def test_support_grasp_and_containment_are_resampled(self):
        scene = load_scene()
        states = SimpleNamespace(OnTop="on", Inside="inside", Touching="touching")
        objects = {}
        for key in scene.objects:
            body = Mock(category="fixture", aabb_center=[0., 0., 0.], aabb_extent=[1., 1., 1.])
            body.name = key
            body.get_position_orientation.return_value = ([0., 0., 0.], [0., 0., 0., 1.])
            body.get_linear_velocity.return_value = body.get_angular_velocity.return_value = [0., 0., 0.]
            body.states = {name: Mock() for name in vars(states).values()}
            for state in body.states.values():
                state.get_value.return_value = False
            objects[key] = body
        can = objects["can"]
        adapter = Mock()
        adapter.holding.return_value = False

        def observe():
            rows = world_objects(scene, objects, {"unit": adapter})
            return next(row for row in rows if row["id"] == "can")

        with patch.dict(sys.modules, {"omnigibson.object_states": states}):
            can.states["on"].get_value.side_effect = lambda table: table is objects["blue_table"]
            initial = observe()
            self.assertEqual(initial["on"], ["blue_table"])
            self.assertEqual(initial["category"], "can_of_soda")
            can.states["on"].get_value.side_effect = None
            adapter.holding.side_effect = lambda item: item is can
            self.assertEqual(observe()["held_by"], "unit")
            adapter.holding.side_effect = None
            can.states["inside"].get_value.side_effect = lambda obj: obj is objects["trash_bin"]
            placed = observe()
        self.assertEqual(placed["inside"], ["trash_bin"])
        self.assertEqual(placed["on"], [])
        self.assertIsNone(placed["held_by"])
        for state in can.states.values():
            self.assertEqual(state.clear_cache.call_count, 3)


class CameraObservationTests(unittest.TestCase):
    def camera(self, value):
        sensor = Mock()
        sensor.get_obs.return_value = ({"rgb": value}, {})
        return sensor

    def test_sign_confidence_and_occlusion(self):
        for value, expected in (([20,195,15], "green"), ([195,10,10], "red"), ([40,40,40], "unknown")):
            self.assertEqual(classify(np.full((240,320,3), value))[0], expected)
        frame = np.full((240,320,3), [15,200,10])
        frame[90:150,120:200] = 0
        self.assertEqual(classify(frame)[0], "unknown")
        self.assertEqual(classify(None)[0], "unknown")

    def test_profile_decides_mounts_without_a_head_or_wrist(self):
        sensor = self.camera(np.zeros((8, 8, 3), dtype=np.uint8))
        robot = SimpleNamespace(name="arm", sensors={"arm:tool:Camera:0": sensor})
        cameras = RobotCameras(robot, {"grasp_view": {"link": "tool"}})
        self.assertEqual(set(cameras.capture()), {"grasp_view"})
        self.assertEqual(RobotCameras(robot, {}).capture(), {})
        with self.assertRaisesRegex(ValueError, "arm:missing:Camera:0"):
            RobotCameras(robot, {"side": {"link": "missing"}})

    def test_overview_keeps_latest_valid_rgb_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "overview.jpg"
            writer = OverviewWriter(destination)
            sensor = self.camera(np.zeros((8, 8, 4), dtype=np.uint8))
            self.assertTrue(writer.capture(sensor))
            with Image.open(destination) as image:
                self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", (8, 8)))
            last = destination.read_bytes()
            sensor.get_obs.return_value = ({}, {})
            with self.assertLogs(level="WARNING"):
                self.assertFalse(writer.capture(sensor))
            self.assertEqual(destination.read_bytes(), last)
            self.assertEqual(list(destination.parent.iterdir()), [destination])

    def test_independent_cameras_and_temporary_missing_frame(self):
        red = np.full((480, 640, 4), [240, 5, 7, 255], dtype=np.uint8)
        blue = np.full((480, 640, 4), [8, 3, 245, 255], dtype=np.uint8)
        head, wrist = self.camera(red), self.camera(blue)
        robot = SimpleNamespace(name="stretch", sensors={"stretch:eef_link:Camera:0": wrist,
                                                          "stretch:eyes:Camera:0": head})
        cameras = RobotCameras(robot, {"head": {"link": "eyes"}, "wrist": {"link": "eef_link"}})
        frames = cameras.capture()
        for name, channel in (("head", 0), ("wrist", 2)):
            with Image.open(io.BytesIO(frames[name])) as image:
                self.assertEqual((image.format, image.size, image.mode), ("JPEG", (640, 480), "RGB"))
                self.assertGreater(image.getpixel((40, 50))[channel], 225)
        wrist.get_obs.return_value = ({"rgb": np.empty((0,), dtype=np.uint8)}, {})
        with self.assertLogs(level="WARNING"):
            self.assertEqual(set(cameras.capture()), {"head"})
        wrist.get_obs.return_value = ({"rgb": blue}, {})
        self.assertEqual(set(cameras.capture()), {"head", "wrist"})
