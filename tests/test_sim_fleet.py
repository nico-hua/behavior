"""In-process tests of the simulator routes and clock. No Kit or GPU required."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from behavior_runtime.sim.fleet import FleetAPI, create_fleet_app
from behavior_runtime.sim.world import JointSimulation


class FakeAdapter:
    current_skill = current_skill_id = phase = None
    step_count = 0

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

    def execute_skill(self, skill, arguments):
        self.phase = skill
        for n in range(3):
            yield f"{self.robot_id}:{skill}:{arguments['target']}:{n}"
        return {"controller_result": "done"}


class FleetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = Path(tmp.name)
        self.scene = load_scene(ROOT / "configs/scenes/rs_int_dual.yaml")
        self.api = FleetAPI(self.scene, self.session.name, port=0)
        self.addCleanup(self.api.close)
        self.client = TestClient(create_fleet_app(self.api), base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.adapters = {rid: FakeAdapter(rid) for rid in self.scene.robots}
        self.calls = []
        self.world = JointSimulation(SimpleNamespace(step=self.calls.append), self.adapters, self.api,
                                     self.session, lambda: [{"id": "can", "on": ["blue_table"], "held_by": None}])
        self.api.publish(0, [], {rid: {"position_m": [n, 0., 0.], "yaw_rad": 0.}
                                 for n, rid in enumerate(self.adapters)},
                         {rid: {"head": rid.encode()} for rid in self.adapters}, {"server": "test"})

    def submit(self, robot, target, *, skill="navigate", **changes):
        context = {"session": self.session.name, "run_id": "run1", "node_id": "n1",
                   "task_id": uuid4().hex, **changes}
        return self.client.post(f"/robots/{robot}/actions",
                                json={"skill": skill, "target": target, "context": context})

    def test_two_generators_advance_in_one_world_step_and_write_separate_evidence(self):
        posts = [self.submit("robot_1", "blue_table"), self.submit("robot_2", "brown_table")]
        for response in posts:
            self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.calls, [])
        state = self.client.get("/scene/state").json()
        self.assertTrue(all(r["busy"] for r in state["robots"].values()))
        self.assertEqual(self.client.post("/reset").status_code, 409)
        for _ in range(4):
            self.world.tick()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.calls[1], {"robot_1": "robot_1:navigate:blue_table:1",
                                         "robot_2": "robot_2:navigate:brown_table:1"})
        self.assertEqual(self.calls[-1], {"robot_1": "idle", "robot_2": "idle"})
        for rid, response in zip(self.adapters, posts):
            result = self.client.get(response.headers["Location"]).json()
            self.assertEqual(result["status"], "succeeded")
            folder = self.session / "tasks" / result["request"]["context"]["task_id"]
            with (folder / "trajectory.jsonl").open(encoding="utf-8") as log:
                trajectory = [json.loads(line) for line in log]
            self.assertEqual([x["tick"] for x in trajectory], [1, 2, 3])
            self.assertTrue(all(x["robot_id"] == rid for x in trajectory))
            entry = json.loads((folder / "robot_actions.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(entry["physical_checks"][0]["skill_id"], result["result"]["skill_id"])
            self.assertEqual(entry["action"]["id"], result["id"])

    def test_per_robot_cancellation_and_snapshots(self):
        left = self.submit("robot_1", "blue_table").headers["Location"]
        right = self.submit("robot_2", "brown_table").headers["Location"]
        self.assertEqual(self.client.get(left.replace("robot_1", "robot_2")).status_code, 404)
        self.world.tick()
        self.assertEqual(self.client.post(left + "/cancel").status_code, 202)
        for _ in range(3):
            self.world.tick()
        self.assertEqual(self.calls[1]["robot_1"], "hold")
        self.assertEqual(self.client.get(left).json()["status"], "cancelled")
        self.assertEqual(self.client.get(right).json()["status"], "succeeded")
        for n, rid in enumerate(self.adapters):
            url = "/robots/" + rid
            self.assertEqual(self.client.get(url + "/cameras/head").content, rid.encode())
            self.assertEqual(self.client.get(url + "/pose").json()["position_m"][0], n)
            self.assertEqual(self.client.get(url + "/status").json()["state"]["session"], self.session.name)

    def test_dynamic_catalog_session_resources_and_reset(self):
        self.assertEqual(self.submit("robot_1", "missing_table").status_code, 400)
        self.assertEqual(self.submit("robot_1", "blue_table", skill="pick").status_code, 400)
        self.assertEqual(self.submit("robot_1", "brown_table", session="stale").status_code, 409)
        self.assertEqual(self.submit("robot_1", "brown_table", task_id="../../bad").status_code, 400)
        self.assertEqual(self.submit("missing", "brown_table").status_code, 404)
        self.assertEqual(self.submit("robot_1", "blue_table").status_code, 202)
        self.assertEqual(self.submit("robot_2", "blue_table").status_code, 409)
        for _ in range(4):
            self.world.tick()
        reset = self.client.post("/reset")
        self.assertEqual(reset.status_code, 202)
        self.assertEqual(self.submit("robot_1", "can", skill="pick").status_code, 409)
        self.assertFalse(self.client.get("/scene/state").json()["ready"])
        self.api.run_reset(lambda: {"success": True})
        self.assertEqual(self.client.get(reset.headers["Location"]).json()["status"], "succeeded")

    def test_failed_reset_keeps_actions_and_stale_images_offline_until_republished(self):
        camera = "/robots/robot_1/cameras/head"
        reset = self.client.post("/reset").headers["Location"]
        self.assertNotIn("position_m", self.client.get("/scene/state").json()["robots"]["robot_1"])
        self.assertEqual(self.client.get(camera).status_code, 503)
        self.api.run_reset(lambda: {"success": False, "error": "unstable"})
        failed = self.client.get(reset).json()
        self.assertEqual(failed["status"], "failed")
        self.assertIn("unstable", failed["error"]["message"])
        self.assertEqual(self.submit("robot_1", "blue_table").status_code, 503)

        retry = self.client.post("/reset", json={}).headers["Location"]
        self.assertNotEqual(retry, reset)
        self.api.run_reset(lambda: {"success": True})
        self.assertEqual(self.client.get(retry).json()["status"], "succeeded")
        self.assertEqual(self.client.get(camera).status_code, 503)
        self.api.publish(4, [], {rid: {} for rid in self.adapters},
                         {rid: {"head": b"new"} for rid in self.adapters}, {}, reset_count=1)
        self.assertEqual(self.client.get(camera).content, b"new")
        self.assertEqual(self.submit("robot_1", "blue_table").status_code, 202)

    def test_reset_clears_slot_history_and_station_but_keeps_unique_task_ids(self):
        tid = uuid4().hex
        old = self.submit("robot_1", "blue_table", task_id=tid).headers["Location"]
        for _ in range(4):
            self.world.tick()
        self.assertTrue(self.api.occupied)
        self.client.post("/reset")
        self.api.run_reset(lambda: {"success": True})
        self.assertIsNone(self.api.scene_state()["robots"]["robot_1"]["last_action_id"])
        self.assertEqual(self.client.get(old).status_code, 404)
        self.assertFalse(self.api.occupied)
        self.api.publish(7, [], {rid: {} for rid in self.adapters}, {rid: {} for rid in self.adapters}, {})
        self.assertEqual(self.submit("robot_1", "blue_table", task_id=tid).status_code, 409)
        self.assertEqual(self.submit("robot_1", "blue_table").status_code, 202)

    def test_station_released_on_measured_departure_and_not_on_small_drift(self):
        self.submit("robot_1", "blue_table")
        for _ in range(4):
            self.world.tick()
        for tick, x, status in [(5, .02, 409), (6, .82, 202)]:
            self.api.publish(tick, [], {"robot_1": {"position_m": [x, 0, 0]}, "robot_2": {}},
                             {rid: {} for rid in self.adapters}, {})
            self.assertEqual(self.submit("robot_2", "blue_table").status_code, status)

    def test_mounted_surface_and_pick_source_reserved_until_action_finishes(self):
        self.api.mounted["robot_1"] = {"blue_table"}
        self.assertEqual(self.submit("robot_1", "brown_table").status_code, 202)
        self.assertEqual(self.submit("robot_2", "blue_table").status_code, 409)
        for _ in range(4):
            self.world.tick()
        self.assertEqual(self.submit("robot_2", "can", skill="pick").status_code, 202)
        self.api.publish(7, [{"id": "can", "on": [], "held_by": "robot_2"}],
                         {rid: {} for rid in self.adapters}, {rid: {} for rid in self.adapters}, {})
        self.assertEqual(self.submit("robot_1", "blue_table").status_code, 409)

    def test_queued_cancel_is_idempotent_and_does_not_cancel_replacement(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda target: self.submit("robot_1", target), ["blue_table", "brown_table"]))
        self.assertCountEqual([r.status_code for r in results], [202, 409])
        accepted = next(r for r in results if r.status_code == 202)
        cancel = accepted.headers["Location"] + "/cancel"
        self.assertEqual(self.client.post(cancel).json()["status"], "cancelled")
        replacement = self.submit("robot_1", "blue_table").headers["Location"]
        self.assertEqual(self.client.post(cancel).json()["status"], "cancelled")
        self.assertEqual(self.client.get(replacement).json()["status"], "queued")
        self.assertEqual(self.calls, [])

    def test_custom_action_reserves_object_by_configured_parameter(self):
        surface = {"type": "object_ref", "description": "Scan surface", "required": True, "role": "surface"}
        self.scene.profiles["stretch"]["skills"]["scan"] = {
            "description": "Scan a surface", "parameters": {"surface": surface}}

        def scan(robot, name):
            return self.client.post(f"/robots/{robot}/actions", json={"skill": "scan", "surface": name})

        self.assertEqual(scan("robot_1", "can").status_code, 400)
        self.assertEqual(scan("robot_1", "blue_table").status_code, 202)
        self.assertEqual(scan("robot_2", "blue_table").status_code, 409)
        self.assertEqual(scan("robot_2", "brown_table").status_code, 202)

    def test_malformed_or_ambiguous_commands_do_not_reserve_actions(self):
        path = "/robots/robot_1/actions"
        for raw in (b'{"skill":', b'{"skill":"pick","skill":"release"}', b'[]'):
            response = self.client.post(path, content=raw, headers={"Content-Type": "application/json"})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post(path, content=b"{}").status_code, 415)
        self.assertEqual(self.client.post("/reset", json={"extra": True}).status_code, 400)
        self.assertEqual(self.client.post("/reset", headers={"Origin": "http://other"}).status_code, 403)
        self.assertEqual(self.submit("robot_1", "blue_table").status_code, 202)

    def test_state_pose_and_images_share_a_copied_sample(self):
        objects = [{"id": "can", "on": ["blue_table"]}]
        poses = {rid: {"position_m": [1., 2., 0.]} for rid in self.adapters}
        images = {rid: {"wrist": b"fresh"} for rid in self.adapters}
        self.api.publish(31, objects, poses, images, {}, captured_at="2026-12-02T00:00:00Z")
        objects[0]["on"].clear()
        poses["robot_1"]["position_m"].clear()
        images["robot_1"].clear()
        state = self.client.get("/scene/state").json()
        pose = self.client.get("/robots/robot_1/pose").json()
        frame = self.client.get("/robots/robot_1/cameras/wrist")
        self.assertEqual(state["objects"][0]["on"], ["blue_table"])
        self.assertEqual(pose["position_m"], [1., 2., 0.])
        self.assertEqual(frame.content, b"fresh")
        self.assertEqual(frame.headers["X-Sample-Id"], str(pose["sample_id"]))
        self.assertEqual(frame.headers["X-Captured-At"], state["captured_at"])
        self.assertEqual(frame.headers["Content-Type"], "image/jpeg")
        self.assertEqual(frame.headers["Cache-Control"], "no-store")
        self.assertEqual(self.client.get("/robots/robot_1/cameras/head").status_code, 503)

    def test_task_cannot_move_to_a_second_robot_or_duplicate_scene_resource(self):
        shared = uuid4().hex
        self.assertEqual(self.submit("robot_1", "blue_table", task_id=shared).status_code, 202)
        self.assertEqual(self.submit("robot_2", "brown_table", task_id=shared).status_code, 409)
        for _ in range(4):
            self.world.tick()
        self.assertEqual(self.submit("robot_2", "can", skill="pick").status_code, 409)
        self.assertEqual(self.submit("robot_1", "can", skill="pick", task_id=shared).status_code, 202)

    def test_proximity_freezes_before_motion_and_records_the_braking_tick(self):
        left = self.adapters["robot_1"]
        left.base_velocity_xy = lambda yaw: (.1, 0.)
        self.adapters["robot_2"].base_pose = lambda: ([.58, 0., .02], 0.)
        response = self.submit("robot_1", "blue_table")
        self.world.tick()
        self.assertEqual(self.calls[0]["robot_1"], "hold")
        row = self.client.get(response.headers["Location"]).json()
        self.assertEqual(row["status"], "failed")
        folder = self.session / "tasks" / row["request"]["context"]["task_id"]
        step = json.loads((folder / "trajectory.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(step["tick"], 1)
        self.assertEqual(step["safety_stop"], "robot_proximity")
        self.assertEqual(step["skill_id"], row["result"]["skill_id"])
        self.assertEqual(row["result"]["steps"], 1)

    def test_measurement_failure_is_local_and_visible_in_the_audit(self):
        response = self.submit("robot_1", "blue_table")
        other = self.submit("robot_2", "brown_table")
        left = self.adapters["robot_1"]
        left.after_step = Mock(side_effect=RuntimeError("State unavailable"))
        left.hold_command = Mock(return_value="hold")
        for _ in range(4):
            self.world.tick()
        row = self.client.get(response.headers["Location"]).json()
        self.assertEqual(row["status"], "failed")
        self.assertIn("State unavailable", row["error"]["message"])
        folder = self.session / "tasks" / row["request"]["context"]["task_id"]
        audit = json.loads((folder / "robot_actions.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(audit["action"]["error"], row["error"])
        left.hold_command.assert_called_once()
        self.assertEqual(self.client.get(other.headers["Location"]).json()["status"], "succeeded")

    def test_fatal_physics_error_invalidates_the_world_and_all_inflight_actions(self):
        replies = [self.submit("robot_1", "blue_table"), self.submit("robot_2", "brown_table")]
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
        action = self.submit("robot_1", "blue_table")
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
