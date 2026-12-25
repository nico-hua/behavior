"""Exercise the mixed scene's actual type profiles and simulation HTTP contract on CPU."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from behavior_runtime.skills import validate_arguments
from api.fleet import FleetAPI, create_fleet_app
from robot.world import JointSimulation


class FixedArm:
    """No mobile base commands, head joints or head camera."""

    step_count = 0
    phase = current_skill = current_skill_id = None

    def __init__(self, rid):
        self.robot_id = rid
        self.received = []

    def base_pose(self):
        return (0., 0., .76), 0.

    def command(self):
        return "idle"

    def hold_command(self):
        return "hold"

    def after_step(self):
        self.step_count += 1
        return {"phase": self.phase, "arm_joint_positions": [0.] * 7}

    def actions(self, skill, *, target=None, object_id=None):
        self.phase = skill
        self.received.append((skill, target, object_id))
        yield skill
        return {"controller_result": skill}


class MixedSimulationTests(unittest.TestCase):
    def setUp(self):
        scene = load_scene(ROOT / "configs/scenes/high_shelf_transfer.yaml")
        self.api = FleetAPI(scene, "mixed", port=0, validate=validate_arguments)
        self.addCleanup(self.api.close)
        self.client = TestClient(create_fleet_app(self.api), base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.objects = [{"id": "water_bottle", "on": ["high_shelf"], "held_by": None}]
        self.api.publish(1, self.objects, {rid: {} for rid in scene.robots},
                         {"franka_1": {"wrist": b"arm"},
                          "stretch_1": {"head": b"front", "wrist": b"side"}}, {})
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.arm = FixedArm("franka_1")
        self.world = JointSimulation(SimpleNamespace(step=lambda commands: None),
                                     {"franka_1": self.arm}, self.api, Path(directory.name),
                                     lambda: self.objects)

    def post(self, rid, skill, **args):
        return self.client.post(f"/robots/{rid}/actions", json={"skill": skill, **args})

    def run_arm(self, skill, **args):
        response = self.post("franka_1", skill, **args)
        self.assertEqual(response.status_code, 202, response.text)
        for _ in range(2):
            self.world.tick()
        row = self.client.get(response.headers["Location"]).json()
        self.assertEqual(row["status"], "succeeded", row)
        self.assertEqual(row["result"]["api_result"], {"controller_result": skill})

    def test_camera_and_command_sets_belong_to_the_robot(self):
        self.assertEqual(self.client.get("/robots/franka_1/cameras/wrist").content, b"arm")
        self.assertEqual(self.client.get("/robots/franka_1/cameras/head").status_code, 404)
        self.assertEqual(self.client.get("/robots/stretch_1/cameras/head").content, b"front")
        self.assertEqual(self.post("stretch_1", "retract").status_code, 400)
        self.assertEqual(self.post("franka_1", "navigate", target="handoff_table").status_code, 400)
        self.assertEqual(self.post("franka_1", "look_at", target="destination_table").status_code, 400)
        self.assertEqual(self.post("franka_1", "observe").status_code, 400)
        self.run_arm("look_at", target="high_shelf")
        self.run_arm("get_gripper_state")
        self.run_arm("retract")
        self.assertEqual(self.arm.received, [("look_at", "high_shelf", None),
                                              ("get_gripper_state", None, None),
                                              ("retract", None, None)])

    def test_pick_follows_actual_surface_and_grasp_ownership(self):
        def stretch_pick():
            return self.post("stretch_1", "pick", target="water_bottle").status_code

        self.assertEqual(stretch_pick(), 409)
        self.objects[0].update(on=["handoff_table"], held_by="franka_1")
        self.run_arm("pick", target="water_bottle")
        self.assertEqual(stretch_pick(), 409)
        self.assertEqual(self.post("franka_1", "place_on", object="water_bottle",
                                  target="destination_table").status_code, 400)
        self.objects[0].update(held_by=None)
        self.run_arm("place_on", object="water_bottle", target="handoff_table")
        self.assertEqual(self.arm.received, [("pick", None, "water_bottle"),
                                              ("place_on", "handoff_table", "water_bottle")])
        self.assertEqual(stretch_pick(), 202)
