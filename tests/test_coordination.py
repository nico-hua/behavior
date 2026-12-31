"""Robot handoffs must satisfy dependencies and fresh physical postconditions."""
import unittest

import numpy as np

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from behavior_runtime.coordination import ReleaseCheck, validate_checkpoints
from behavior_runtime.placement import validate_placements
from central_planner.models import Plan
from robot_agents.turtlebot_vlm_agent.vision import classify
from tests.verify_cooperation import has_evidence


def sample_plan(scene):
    return Plan.model_validate({"tasks": [
        {"id": key, "robot_id": c.robot, "description": key, "depends_on": c.after,
         "placement": c.placement} for key, c in scene.checkpoints.items()
    ]})


class CoordinationTests(unittest.TestCase):
    def test_only_instant_read_may_have_no_motion_samples(self):
        scene = load_scene(ROOT / "configs/scenes/warehouse_transport.yaml")
        skills = scene.profiles["franka"]["skills"]
        query = "get_gripper_state"
        record = {"request": {"skill": query}, "before": {"tick": 117}, "after": {"tick": 117}}
        checks = {"a": record}
        self.assertTrue(has_evidence("a", query, checks, set(), skills))
        self.assertFalse(has_evidence("b", query, checks, set(), skills))
        self.assertFalse(has_evidence("a", "pick", checks, {"a"}, skills))
        record["after"]["tick"] += 1
        self.assertFalse(has_evidence("a", query, checks, set(), skills))
        record["request"]["skill"] = "pick"
        record["after"]["tick"] = 117
        self.assertFalse(has_evidence("a", "pick", checks, set(), skills))
        record["after"]["tick"] += 1
        self.assertTrue(has_evidence("a", "pick", checks, {"a"}, skills))

    def test_configured_routes_and_skills(self):
        for name in ("dual_buffer_swap", "inspection_delivery", "kitchen_preparation",
                     "warehouse_transport", "collaborative_packing"):
            with self.subTest(scene=name):
                scene = load_scene(ROOT / f"configs/scenes/{name}.yaml")
                plan = sample_plan(scene)
                initial = {"objects": [{"id": k, "on": [o["initial_relations"]["on"]]}
                                      for k, o in scene.objects.items() if "on" in o["initial_relations"]]}
                plan.validate_for(set(scene.robots))
                validate_placements(scene, plan, initial)
                validate_checkpoints(scene, plan)
                # A robot cannot use the shared area before its predecessor releases it.
                plan.tasks[-1].depends_on = []
                with self.assertRaises(ValueError):
                    validate_checkpoints(scene, plan)

    def test_retreat_not_implied_by_placement(self):
        scene = load_scene(ROOT / "configs/scenes/dual_buffer_swap.yaml")
        rule = scene.checkpoints["stage_can"]
        check = ReleaseCheck(scene, {"node_id": "stage_can", "robot_id": rule.robot,
                                     "session": "s", "placement": rule.placement})
        state = {"session": "s", "ready": True, "objects": [{"id": "blue_table", "position_m": [-1.2,-.62,.25]}],
                 "robots": {"robot_1": {"busy": False, "position_m": [-.45,0,0]}}}
        check.actions = ["pick", "place_on", "navigate"]
        with self.assertRaises(ValueError):
            check.check(state)
        state["robots"]["robot_1"]["position_m"] = [-1.18,0,0]
        check.check(state)

    def test_sign_confidence_and_occlusion(self):
        for value, expected in (([20,195,15], "green"), ([195,10,10], "red"), ([40,40,40], "unknown")):
            self.assertEqual(classify(np.full((240,320,3), value))[0], expected)
        frame = np.full((240,320,3), [15,200,10])
        frame[90:150,120:200] = 0
        self.assertEqual(classify(frame)[0], "unknown")
        self.assertEqual(classify(None)[0], "unknown")

    def test_green_only_after_inspection_and_retreat(self):
        scene = load_scene(ROOT / "configs/scenes/inspection_delivery.yaml")
        task = {"node_id":"inspect", "robot_id":"turtlebot_1", "session":"s"}
        check = ReleaseCheck(scene, task)
        robot = {"busy":False, "parked":True, "reading":"green"}
        state = {"session":"s", "ready":True, "robots":{"turtlebot_1":robot}, "objects":[]}
        with self.assertRaises(ValueError):
            check.check(state)
        check.actions = ["navigate","inspect_sign","return_home"]
        check.check(state)
        for color, parked in (("red",True),("unknown",True),("green",False)):
            robot.update(reading=color, parked=parked)
            with self.assertRaises(ValueError):
                check.check(state)
