"""Kitchen dispatch, cabinet interlocks and side-approach IK without a simulator."""
import unittest

import numpy as np

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from behavior_runtime.coordination import ReleaseCheck, validate_checkpoints
from behavior_runtime.placement import validate_placements
from central_planner.models import Plan
from robot_agents.fetch_vlm_agent.robot.motion import door_state, forward, segment
from robot_agent.skills import function_tools


class KitchenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = load_scene(ROOT / "configs/scenes/kitchen_preparation.yaml")
        cls.plan = Plan.model_validate({"tasks": [
            {"id": "milk", "robot_id": "fetch_1", "description": "开柜拿牛奶到暂存台",
             "placement": {"object": "milk_carton", "target": "staging_table"}},
            {"id": "water", "robot_id": "stretch_1", "description": "送矿泉水再退回工作台",
             "placement": {"object": "water_bottle", "target": "breakfast_water"}},
            {"id": "serve", "robot_id": "fetch_1", "description": "送达牛奶",
             "depends_on": ["milk", "water"],
             "placement": {"object": "milk_carton", "target": "breakfast_milk"}},
            {"id": "close_cabinet", "robot_id": "fetch_1", "description": "关门", "depends_on": ["serve"]},
        ]})

    def test_scene_and_gate(self):
        scene = self.scene
        tools = {t["function"]["name"] for t in function_tools(scene, "fetch", robot_id="fetch_1")}
        self.assertTrue({"navigate", "pick_from_cabinet", "open_cabinet", "close_cabinet"} <= tools)
        snapshot = {"objects": [{"id": "milk_carton", "on": ["cabinet_shelf"]},
                                {"id": "water_bottle", "on": ["supply_table"]}]}
        self.plan.validate_for(set(scene.robots))
        validate_placements(scene, self.plan, snapshot)
        validate_checkpoints(scene, self.plan)
        for i, parents in [(2, ["milk"]), (3, ["milk", "water"])]:
            data = self.plan.model_dump()
            data["tasks"][i]["depends_on"] = parents
            with self.assertRaises(ValueError):
                validate_checkpoints(scene, Plan.model_validate(data))

    def test_jammed_door_never_counts_as_closed(self):
        task = dict(node_id="close_cabinet", robot_id="fetch_1", session="demo")
        check = ReleaseCheck(self.scene, task)
        check.observe({"event": "tool_result", "tool": "get_cabinet_state",
                       "status": "succeeded", "action_id": "read"})
        check.observe({"event": "tool_result", "tool": "close_cabinet",
                       "status": "succeeded", "action_id": "close"})
        robot = {"busy": False, **door_state(-.06)}
        state = {"session": "demo", "ready": True, "robots": {"fetch_1": robot}, "objects": []}
        with self.assertRaisesRegex(ValueError, "door_closed"):
            check.check(state)
        robot.update(door_state(-.003))
        check.check(state)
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
