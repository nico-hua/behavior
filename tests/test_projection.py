"""Online models see physical data and their own goals, never a grading recipe."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import yaml

from behavior_runtime.config import DEFAULT_SCENE, Layout, load_scene, read_yaml
from robot_agent.archive import MessageArchive
from robot_agent.config import AgentConfig
from robot_agent.robot_client import RobotClient
from robot_agent.skills import function_tools
from robot_agent.worker import VLMWorker
from tests.agent_fixtures import REPORT, TASK, call, reply, report, task


class ProjectionTests(unittest.TestCase):
    def test_layout_rejects_checkpoint_even_when_empty(self):
        with self.assertRaises(ValueError):
            Layout.model_validate(dict(read_yaml(DEFAULT_SCENE), checkpoints={}))

    def test_every_scene_loads_without_checkpoint_or_robot_assignments(self):
        for path in DEFAULT_SCENE.parent.glob("*.yaml"):
            with self.subTest(path=path):
                scene = load_scene(path)
                self.assertNotIn("checkpoints", scene.layout)
                self.assertFalse(any(robot["description"] for robot in scene.robots.values()))
                ctx = scene.context({"objects": [], "robots": {}})
                for robot in ctx["robots"]:
                    tools = function_tools(scene, robot["type"], robot_id=robot["id"])
                    self.assertEqual(set(robot["skills"]), {t["function"]["name"] for t in tools})

    def test_live_fields_allowlist_facts_and_unknowns(self):
        scene = load_scene(DEFAULT_SCENE.parent / "inspection_delivery.yaml")
        scene.description = scene.objects["water_bottle"]["description"] = "forbidden"
        scene.robots["turtlebot_1"]["description"] = "forbidden"
        snapshot = {"robots": {"turtlebot_1": {"position_m": [0, 1, 2], "reading": "forbidden",
                                               "last_action_id": "forbidden", "packed": ["forbidden"]}},
                    "objects": [{"id": "access_sign", "color": "forbidden", "evaluation": "forbidden",
                                 "aabb_extent_m": [.035, .40, .34]},
                                {"id": "water_bottle", "inside": [], "on": ["meeting_table"]}]}
        ctx = scene.context(snapshot)
        objects = {o["id"]: o for o in ctx["scene"]["objects"]}
        self.assertNotIn("forbidden", str(ctx))
        self.assertNotIn("rgba", str(ctx))
        self.assertEqual(objects["water_bottle"]["on"], ["meeting_table"])
        self.assertEqual(objects["water_bottle"]["inside"], [])
        self.assertIsNone(objects["water_bottle"]["position_m"])
        self.assertEqual(objects["access_sign"]["dimensions_m"], [.035, .40, .34])
        self.assertIn("source", ctx["scene"])
        self.assertEqual(ctx["robots"][0]["state"]["position_m"], [0, 1, 2])
        self.assertIsNone(ctx["robots"][1]["state"]["position_m"])

    def test_bindings_reference_real_objects_and_restrict_station_enums(self):
        path = DEFAULT_SCENE.parent / "inspection_delivery.yaml"
        data = read_yaml(path)
        data["robots"][0]["workspace"]["bindings"] = {"sign": "missing"}
        with self.assertRaises(ValueError):
            Layout.model_validate(data)
        scene = load_scene(path)
        tools = function_tools(scene, "turtlebot", robot_id="turtlebot_1")
        nav = next(t["function"] for t in tools if t["function"]["name"] == "navigate")
        self.assertEqual(nav["parameters"]["properties"]["target"]["enum"], ["sign_station"])

    def test_invalid_calibration_is_rejected_before_start(self):
        scene = read_yaml(DEFAULT_SCENE.parent / "warehouse_transport.yaml")
        robot = next(r for r in scene["robots"] if r["type"] == "freight")
        with TemporaryDirectory() as root:
            path = Path(root) / "custom.yaml"
            for stations in ("dock_a", ["water_bottle"], [], ["dock_a", "dock_a"], None):
                bindings = {"tray": "freight_1_tray"}
                if stations is not None:
                    bindings["stations"] = stations
                robot["workspace"]["bindings"] = bindings
                path.write_text(yaml.safe_dump(scene), encoding="utf-8")
                with self.subTest(stations=stations), self.assertRaises(ValueError):
                    load_scene(path)

    def test_get_pose_sheds_simulator_state(self):
        client = RobotClient("http://sim", cameras=(), skills={"get_robot_pose"}, context={"session": "demo"})
        payload = {"session": "demo", "position_m": [1, 2, 3], "yaw_rad": 0,
                   "packed": "forbidden", "reading": "forbidden", "door_open": "forbidden"}
        with patch.object(client, "_json", return_value=payload):
            result = client.run_tool("get_robot_pose", {})
        self.assertEqual(result["pose"]["position_m"], [1, 2, 3])
        self.assertNotIn("forbidden", str(result))


class DispatchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "task"
        self.archive = MessageArchive(self.folder, "model-key")
        self.scene = load_scene()
        self.scene.robots["robot_1"]["description"] = "forbidden"
        self.scene.objects["can"]["description"] = "forbidden"
        self.worker = VLMWorker("robot_1", self.scene, AgentConfig("http://vlm", "test", "model-key"), "http://sim")
        self.events = []
        self.frames = None
        self.assignment = dict(task("robot_1"), completion={"actions": ["forbidden"]}, objects=["forbidden"],
                               description="将易拉罐（can）放入垃圾桶（trash_bin）。",
                               required_skills=["forbidden"], resources=["forbidden"],
                               goal={"predicate": "forbidden"}, placement={"object": "forbidden"},
                               context={"scene_id": self.scene.id, "tick": 13, "frame": "world",
                                        "object_ids": ["can"], "evaluation": "forbidden",
                                        "objects": [{"id": "can", "name": "易拉罐", "on": ["brown_table"],
                                                     "description": "forbidden", "simulation": "forbidden"}]},
                               dependency_results={"prev": {"summary": "盒子", "evaluation": "forbidden"}})

    def execute(self, *responses, tool_results=()):
        frame = {"session": "demo", self.worker.cameras[0]: {
            "data": b"original", "sample_id": 2, "captured_at": "now"}}
        with patch.object(RobotClient, "observe", return_value=frame, side_effect=self.frames), \
                patch.object(RobotClient, "confirm_session", return_value=True), \
                patch.object(RobotClient, "run_tool", side_effect=tool_results) as self.action, \
                patch("robot_agent.loop.post_chat", side_effect=responses) as self.chat:
            return self.worker.run(self.assignment, threading.Event(), self.archive, self.events.append)

    def test_no_completion_or_skill_recipe_and_no_unrelated_descriptors(self):
        result = self.execute(reply(report(evidence_refs=["observation:1"])))
        self.assertTrue(result["success"], result)
        payload = self.chat.call_args.args[1]
        self.assertNotIn("forbidden", str(payload))
        self.assertNotIn("水瓶", str(payload["messages"][:2]))
        self.assertIn("盒子", str(payload["messages"][:2]))
        message = json.loads(payload["messages"][1]["content"])
        self.assertEqual(message, {"description": "将易拉罐（can）放入垃圾桶（trash_bin）。",
                                   "dependency_results": {"prev": {"summary": "盒子"}}})
        self.assertEqual(result["evidence_refs"], ["observation:1"])

    def test_unconfirmed_distinct_from_unknown_action_or_failure(self):
        result = self.execute(reply(call(REPORT, task_id=TASK, status="unconfirmed", summary="无法确认",
                                         failure_reason="遮挡", evidence_refs=["observation:1"])))
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["success"])
        self.assertEqual(result["failure_reason"], "遮挡")

    def test_unseen_evidence_cannot_be_cited(self):
        result = self.execute(reply(report(evidence_refs=["observation:10"])))
        self.assertFalse(result["success"])
        self.assertIn("invalid_report", result["failure_reason"])

    def test_bounded_recovery_and_request_trace(self):
        self.assignment["max_local_retries"] = 1
        result = self.execute(reply(call("release", "a")), reply(call("release", "b")),
                              reply(report()), tool_results=[{"status": "failed"}, {"status": "failed"}])
        self.assertFalse(result["success"])
        self.assertEqual(self.action.call_count, 2)
        self.assertEqual(result["local_retries"], 1)
        self.assertEqual([e["event"] for e in self.events if e["event"].startswith("local_recovery")],
                         ["local_recovery", "local_recovery_exhausted"])
        requests = [json.loads(row) for row in (self.folder / "requests.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0]["tools"], self.chat.call_args_list[0].args[1]["tools"])
        self.assertEqual([t["function"]["name"] for t in requests[-1]["tools"]], [REPORT])
        self.assertNotIn("model-key", str(requests))
        self.assertNotIn("data:image", str(requests))
        self.assertGreater(requests[-1]["message_count"], requests[0]["message_count"])
        self.assertEqual(requests[0]["visible_image_messages"], [3])
        self.assertEqual(requests[-1]["visible_image_messages"], [6, 9])

    def test_failed_tool_can_be_followed_by_model_selected_recovery(self):
        self.assignment["max_local_retries"] = 1
        result = self.execute(reply(call("release", "a")), reply(call("observe", "b")),
                              reply(report(evidence_refs=["tool:2"])), tool_results=[{"status": "failed"}])
        self.assertTrue(result["success"], result)
        self.assertEqual(self.action.call_count, 1)

    def test_success_report_has_traceable_observation_by_default(self):
        result = self.execute(reply(report()))
        self.assertEqual(result["evidence_refs"], ["observation:1"])
        self.assertEqual(result["local_retries"], 0)

    def test_failure_record_is_not_evidence_for_success(self):
        result = self.execute(reply(call("release")), reply(report(evidence_refs=["tool:1"])),
                              tool_results=[{"status": "failed"}])
        self.assertFalse(result["success"])
        self.assertEqual(result["local_retries"], 0)

    def test_feedback_event_links_allowed_tool_output(self):
        self.worker = VLMWorker("turtlebot_1", load_scene(DEFAULT_SCENE.parent / "inspection_delivery.yaml"),
                                AgentConfig("http://vlm", "test", "model-key"), "http://sim")
        self.assignment = task("turtlebot_1")
        result = self.execute(reply(call("inspect_sign")), reply(report()),
                              tool_results=[{"status": "succeeded", "feedback": {"reading": "green"}}])
        self.assertTrue(result["success"], result)
        event = next(e for e in self.events if e["event"] == "tool_result")
        self.assertEqual(event["feedback"], {"reading": "green"})
        self.assertEqual(event["evidence_ref"], "tool:1")

    def test_no_recovery_when_budget_is_zero(self):
        self.assignment["max_local_retries"] = 0
        result = self.execute(reply(call("release", "a")), reply(call("release", "b")),
                              tool_results=[{"status": "failed"}])
        self.assertFalse(result["success"])
        self.assertEqual(result["local_retries"], 0)
        self.assertEqual(self.action.call_count, 1)

    def test_status_must_agree_with_legacy_flag(self):
        result = self.execute(reply(report(status="failed", failure_reason="错误")))
        self.assertFalse(result["success"])
        self.assertIn("invalid_report", result["failure_reason"])

    def test_request_manifest_failure_stops_before_model_or_action(self):
        with patch.object(self.archive, "record_request", side_effect=OSError("disk full")):
            result = self.execute(reply(call("release")))
        self.assertFalse(result["success"])
        self.chat.assert_not_called()
        self.action.assert_not_called()

    def test_unavailable_observation_is_not_success_evidence(self):
        self.frames = [{"session": "demo", "head": {"data": b"ok", "sample_id": 1, "captured_at": "now"}},
                       {"session": "demo", "head": None}]
        result = self.execute(reply(call("observe")), reply(report(evidence_refs=["tool:1"])))
        self.assertFalse(result["success"])
