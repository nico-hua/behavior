"""Kitchen skills, cabinet travel and side-approach IK without a simulator."""
import unittest

import numpy as np

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from robot_agents.fetch_vlm_agent.robot.motion import door_state, forward, segment
from robot_agent.skills import function_tools


class KitchenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = load_scene(ROOT / "configs/scenes/kitchen_preparation.yaml")

    def test_kitchen_tools(self):
        scene = self.scene
        tools = {t["function"]["name"] for t in function_tools(scene, "fetch", robot_id="fetch_1")}
        self.assertTrue({"navigate", "pick_from_cabinet", "open_cabinet", "close_cabinet"} <= tools)

    def test_jammed_door_never_counts_as_closed(self):
        self.assertFalse(door_state(-.06)["door_closed"])
        self.assertTrue(door_state(-.003)["door_closed"])
        self.assertTrue(door_state(-.23)["door_open"])
        with self.assertRaises(RuntimeError):
            door_state(-.3)

    def test_arm_reaches_handle_and_serving_stations(self):
        reset = self.scene.profiles["fetch"]["simulation"]["reset_joint_pos"]
        q = np.array(reset)[[4, 6, 7, 8, 9, 10, 11]]
        # Docked facing -Y. The hand maintains a horizontal pinch axis.
        for point in ((.623, -.30, .71), (.623, -.547, .71), (.538, -.547, .71),
                      (.56, -.32, .655), (.80, -.32, .655), (.80, -.32, .71),
                      (.56, -.32, .71), (.56, 0., .712), (.80, 0., .658),
                      (.56, 0., .71), (.56, .32, .71), (.80, .32, .66),
                      # Clear the counter before realigning with the open door.
                      (.56, .32, .66), (.47, .05, .71), (.47, -.22, .71),
                      (.47, -.44, .71), (.525, -.549, .71), (.615, -.549, .71)):
            for q in segment(q, np.array(point)):
                pass
            position, rotation = forward(q)
            np.testing.assert_allclose(position, point, atol=.002)
            np.testing.assert_allclose(rotation, np.eye(3), atol=.015)
