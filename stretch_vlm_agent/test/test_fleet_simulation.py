"""In-process tests of the simulator routes and clock. No Kit or GPU required."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

from fastapi.testclient import TestClient

from api.fleet import FleetAPI, create_fleet_app
from robot.world import JointSimulation


class FakeScene:
    id = "new-room"
    digest = "fixture"
    robots = {"left": {"type": "stretch"}, "right": {"type": "stretch"}}
    objects = {"cart": {"roles": ["navigation_station", "surface"]},
               "box": {"roles": ["graspable"]},
               "bin": {"roles": ["navigation_station", "container"]}}

    def by_role(self, role):
        return [name for name, spec in self.objects.items() if role in spec["roles"]]


class FakeAdapter:
    current_skill = current_skill_id = phase = None
    step_count = 0
    stations = ("cart", "bin")

    def __init__(self, robot_id):
        self.robot_id = robot_id

    def command(self):
        return "idle"

    def hold_command(self):
        return "hold"

    def after_step(self):
        self.step_count += 1
        return {"phase": self.phase, "base_command": [0, 0]}

    def base_pose(self):
        return [0., 0., 0.], 0.

    def actions(self, skill, target, object_id):
        self.phase = skill
        for n in range(3):
            yield f"{self.robot_id}:{skill}:{target}:{n}"
        return {"controller_result": "done"}


class FleetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = Path(tmp.name)
        self.api = FleetAPI(FakeScene(), self.session.name, port=0)
        self.client = TestClient(create_fleet_app(self.api), base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.adapters = {rid: FakeAdapter(rid) for rid in FakeScene.robots}
        self.calls = []
        self.world = JointSimulation(SimpleNamespace(step=self.calls.append), self.adapters, self.api,
                                     self.session, lambda: [{"id": "box", "on": ["cart"], "held_by": None}])
        self.api.publish(0, [], {rid: {"position_m": [n, 0., 0.], "yaw_rad": 0.}
                                 for n, rid in enumerate(self.adapters)},
                         {rid: {"head": rid.encode()} for rid in self.adapters}, {"server": "test"})

    def submit(self, robot, target, *, skill="navigate", **changes):
        context = {"session": self.session.name, "run_id": "run1", "node_id": "n1",
                   "task_id": uuid4().hex, **changes}
        return self.client.post(f"/robots/{robot}/actions",
                                json={"skill": skill, "target": target, "context": context})

    def test_two_generators_advance_in_one_world_step_and_write_separate_evidence(self):
        posts = [self.submit("left", "cart"), self.submit("right", "bin")]
        for response in posts:
            self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.calls, [])
        state = self.client.get("/scene/state").json()
        self.assertTrue(all(r["busy"] for r in state["robots"].values()))
        self.assertEqual(self.client.post("/reset").status_code, 409)
        for _ in range(4):
            self.world.tick()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.calls[1], {"left": "left:navigate:cart:1", "right": "right:navigate:bin:1"})
        self.assertEqual(self.calls[-1], {"left": "idle", "right": "idle"})
        for rid, response in zip(self.adapters, posts):
            result = self.client.get(response.headers["Location"]).json()
            self.assertEqual(result["status"], "succeeded")
            folder = self.session / "tasks" / result["request"]["context"]["task_id"]
            trajectory = [json.loads(s) for s in (folder / "trajectory.jsonl").read_text().splitlines()]
            self.assertEqual([x["tick"] for x in trajectory], [1, 2, 3])
            self.assertTrue(all(x["robot_id"] == rid for x in trajectory))
            entry = json.loads((folder / "robot_actions.jsonl").read_text())
            self.assertEqual(entry["physical_checks"][0]["skill_id"], result["result"]["skill_id"])
            self.assertEqual(entry["action"]["id"], result["id"])

    def test_per_robot_cancellation_and_snapshots(self):
        left = self.submit("left", "cart").headers["Location"]
        right = self.submit("right", "bin").headers["Location"]
        self.assertEqual(self.client.get(left.replace("left", "right")).status_code, 404)
        self.world.tick()
        self.assertEqual(self.client.post(left + "/cancel").status_code, 202)
        for _ in range(3):
            self.world.tick()
        self.assertEqual(self.calls[1]["left"], "hold")
        self.assertEqual(self.client.get(left).json()["status"], "cancelled")
        self.assertEqual(self.client.get(right).json()["status"], "succeeded")
        for n, rid in enumerate(self.adapters):
            url = "/robots/" + rid
            self.assertEqual(self.client.get(url + "/cameras/head").content, rid.encode())
            self.assertEqual(self.client.get(url + "/pose").json()["position_m"][0], n)
            self.assertEqual(self.client.get(url + "/status").json()["state"]["session"], self.session.name)

    def test_dynamic_catalog_session_resources_and_reset(self):
        self.assertEqual(self.submit("left", "blue_table").status_code, 400)
        self.assertEqual(self.submit("left", "cart", skill="pick").status_code, 400)
        self.assertEqual(self.submit("left", "bin", session="stale").status_code, 409)
        self.assertEqual(self.submit("left", "bin", task_id="../../bad").status_code, 400)
        self.assertEqual(self.submit("missing", "bin").status_code, 404)
        self.assertEqual(self.submit("left", "cart").status_code, 202)
        self.assertEqual(self.submit("right", "cart").status_code, 409)
        for _ in range(4):
            self.world.tick()
        reset = self.client.post("/reset")
        self.assertEqual(reset.status_code, 202)
        self.assertIn(self.submit("left", "box", skill="pick").status_code, (409, 503))
        self.assertFalse(self.client.get("/scene/state").json()["ready"])
        self.api.run_one(None, reset=lambda: {"success": True})
        self.assertEqual(self.client.get(reset.headers["Location"]).json()["status"], "succeeded")

    def test_task_cannot_move_to_a_second_robot_or_duplicate_scene_resource(self):
        shared = uuid4().hex
        self.assertEqual(self.submit("left", "cart", task_id=shared).status_code, 202)
        self.assertEqual(self.submit("right", "bin", task_id=shared).status_code, 409)
        for _ in range(4):
            self.world.tick()
        self.assertEqual(self.submit("right", "box", skill="pick").status_code, 409)
        self.assertEqual(self.submit("left", "box", skill="pick", task_id=shared).status_code, 202)

    def test_proximity_freezes_before_motion_and_records_the_braking_tick(self):
        left = self.adapters["left"]
        left.base_cmd = (.1, 0.)
        self.adapters["right"].base_pose = lambda: ([.58, 0., .02], 0.)
        response = self.submit("left", "cart")
        self.world.tick()
        self.assertEqual(self.calls[0]["left"], "hold")
        row = self.client.get(response.headers["Location"]).json()
        self.assertEqual(row["status"], "failed")
        folder = self.session / "tasks" / row["request"]["context"]["task_id"]
        step = json.loads((folder / "trajectory.jsonl").read_text())
        self.assertEqual(step["tick"], 1)
        self.assertEqual(step["safety_stop"], "robot_proximity")
        self.assertEqual(step["skill_id"], row["result"]["skill_id"])
        self.assertEqual(row["result"]["steps"], 1)

    def test_measurement_failure_is_local_and_visible_in_the_audit(self):
        response = self.submit("left", "cart")
        other = self.submit("right", "bin")
        left = self.adapters["left"]
        left.after_step = Mock(side_effect=RuntimeError("State unavailable"))
        left.hold_command = Mock(return_value="hold")
        for _ in range(4):
            self.world.tick()
        row = self.client.get(response.headers["Location"]).json()
        self.assertEqual(row["status"], "failed")
        self.assertIn("State unavailable", row["error"]["message"])
        folder = self.session / "tasks" / row["request"]["context"]["task_id"]
        audit = json.loads((folder / "robot_actions.jsonl").read_text())
        self.assertEqual(audit["action"]["error"], row["error"])
        left.hold_command.assert_called_once()
        self.assertEqual(self.client.get(other.headers["Location"]).json()["status"], "succeeded")

    def test_fatal_physics_error_invalidates_the_world_and_all_inflight_actions(self):
        replies = [self.submit("left", "cart"), self.submit("right", "bin")]
        self.world.env.step = Mock(side_effect=RuntimeError("Physics crashed"))
        with self.assertRaisesRegex(RuntimeError, "Physics crashed"):
            self.world.tick()
        self.assertFalse(self.client.get("/scene/state").json()["ready"])
        for response in replies:
            row = self.client.get(response.headers["Location"]).json()
            self.assertEqual(row["status"], "failed")
            self.assertIn("Physics crashed", row["error"]["message"])
            self.assertFalse(self.world.running)

    def test_viewer_rejects_invalid_frames_and_updates_only_on_physics_thread(self):
        pose = {"camera_eye": [1.0, 0., 1.], "camera_target": [0., 0., 0.]}
        for invalid in ({"camera_eye": None}, {"camera_target": [1., 2.]},
                        {"camera_target": [1., 0., 1.]}, {"camera_target": [1., True, 0.]},
                        {"focal_length_mm": -3}, {"focal_length_mm": True},
                        {"camera_eye": ["NaN", 2., 1.]}, {"other": 3}):
            reply = self.client.put("/viewer/camera", json={**pose, **invalid})
            self.assertEqual(reply.status_code, 400, reply.text)
        action = self.submit("left", "cart")
        update = self.client.put("/viewer/camera", json=pose)
        self.assertEqual(update.status_code, 202)
        self.assertEqual(update.json()["status"], "queued")
        apply = Mock()
        self.api.apply_viewer(apply)
        apply.assert_called_once_with(**pose, focal_length_mm=12.5)
        self.assertEqual(self.client.get("/scene/state").json()["viewer"]["status"], "succeeded")
        self.assertEqual(self.client.get(action.headers["Location"]).json()["status"], "queued")
        self.assertEqual(self.client.put("/viewer/camera", json={**pose, "focal_length_mm": 9.}).status_code, 202)
        self.api.apply_viewer(Mock(side_effect=ValueError("bad camera")))
        self.assertEqual(self.client.get("/scene/state").json()["viewer"]["status"], "failed")
