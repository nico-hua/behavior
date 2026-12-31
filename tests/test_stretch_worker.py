"""Exercise the actual VLM loop with local camera/actuator and model responses."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import yaml

from robot_agent.skills import function_tools, validate_arguments, validate_skills
from robot_agent.worker import VLMWorker
from robot_agent.config import AgentConfig
from robot_agent.robot_client import RobotClient
from tests.agent_fixtures import REPORT, TASK, call, reply, report, task


PROFILE = Path(__file__).resolve().parents[1] / "configs/robot_types/stretch/skills.yaml"
ACTION = "e" * 32


class Scene:
    def __init__(self):
        self.objects = {
            "desk": {"name": "白桌", "roles": ["navigation_station", "surface"]},
            "mug": {"name": "杯子", "roles": ["graspable"]},
            "box": {"name": "盒子", "roles": ["container"]},
        }
        self.robots = {key: {"type": "stretch", "description": key} for key in ("left", "right")}
        profile = yaml.safe_load(PROFILE.with_name("robot.yaml").read_text(encoding="utf-8"))
        self.profiles = {"stretch": {**profile, **yaml.safe_load(PROFILE.read_text(encoding="utf-8"))}}

    def by_role(self, role):
        return [key for key, value in self.objects.items() if role in value["roles"]]


def worker(scene, robot="left", steps=2):
    config = AgentConfig(base_url="http://model/v1", model="fake", api_key="secret", max_steps=steps)
    return VLMWorker(robot, scene, config, "http://sim")


class SkillTests(unittest.TestCase):
    def test_profile_has_no_host_tools_or_invalid_signatures(self):
        skills = Scene().profiles["stretch"]["skills"]
        validate_skills(skills, "stretch")
        validate_skills({"observe": skills["observe"]}, "stretch")
        for name, spec in [
            (REPORT, skills["observe"]), ("pick", skills["navigate"]), ("release", skills["pick"]),
            ("move_base", {"description": "走", "parameters": {
                "distance_m": {"type": "object_ref", "role": "number", "required": True, "description": "x"}}}),
            ("navigate", {"parameters": {}}), ("rotate_base", skills["move_base"]),
        ]:
            with self.subTest(skill=name), self.assertRaises(ValueError):
                validate_skills({name: spec}, "stretch")

    def test_scene_ids_and_profile_bounds_are_authoritative(self):
        scene = Scene()
        self.assertEqual(len(function_tools(scene, "stretch")), 11)
        del scene.objects["box"]
        scene.profiles["stretch"]["skills"]["move_base"]["parameters"]["distance_m"]["min_abs"] = .15
        tools = {t["function"]["name"]: t["function"]["parameters"] for t in function_tools(scene, "stretch")}
        self.assertNotIn("place_in", tools)
        self.assertEqual(tools["pick"]["properties"]["target"]["enum"], ["mug"])
        self.assertEqual(validate_arguments(scene, "stretch", "pick", {"target": "mug"}), {"target": "mug"})
        for name, args in [
            ("pick", {"target": "can"}), ("pick", {"target": "desk"}), ("look", {}),
            ("navigate", {"target": "mug"}), ("look", {"pan_deg": True}),
            ("move_base", {"distance_m": -.1}), ("rotate_base", {"angle_deg": float("nan")}),
            ("release", {"context": {}}), (REPORT, {}), ("place_on", {"object": "mug"}),
        ]:
            with self.subTest(tool=name, args=args), self.assertRaises(ValueError):
                validate_arguments(scene, "stretch", name, args)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.scene = Scene()
        self.worker = worker(self.scene)
        self.events = []
        self.cancel = threading.Event()
        self.paths = []
        self.session = "demo"

    def request(self, client, path, *, deadline, body=None):
        self.paths.append((client.base_url + path, body))
        if path == "/status":
            payload = {"ready": True, "state": {"session": self.session}}
        elif path.startswith("/cameras/"):
            headers = Message()
            headers["Content-Type"] = "image/jpeg"
            headers["X-Sample-Id"] = str(sum(p == client.base_url + path for p, _ in self.paths))
            headers["X-Captured-At"] = "2026-01-01T00:00:01+00:00"
            return 200, headers, b"\xff\xd8mock\xff\xd9"
        elif path == "/pose":
            payload = {"id": client.base_url.split("/")[-1], "session": "demo"}
        elif path == "/actions":
            return 202, {}, json.dumps({"id": ACTION, "request": body}).encode()
        elif path == "/actions/" + ACTION:
            request = next(body for _, body in self.paths if body)
            payload = {"id": ACTION, "request": request, "status": "succeeded",
                       "ended_at": "2026-01-01T00:00:00+00:00"}
        else:
            self.fail(path)
        return 200, {}, json.dumps(payload).encode()

    def execute(self, *replies, assignment=None, archive=None):
        with patch.object(RobotClient, "_request", autospec=True, side_effect=self.request), \
                patch("robot_agent.loop.post_chat", side_effect=replies) as self.chat:
            return self.worker.run(assignment or task(), self.cancel, archive, self.events.append)

    def test_dispatch_binds_robot_session_and_task_and_report_is_local(self):
        result = self.execute(reply(call("get_robot_pose", "pose")),
                              reply(call("pick", target="mug")), reply(report()))
        self.assertEqual(result["status"], "succeeded")
        self.assertIs(result["success"], True)
        self.assertEqual(result["task_id"], TASK)
        self.assertEqual(result["summary"], "放好了")
        self.assertTrue(all(path.startswith("http://sim/robots/left/") for path, _ in self.paths))
        self.assertIn(("http://sim/robots/left/pose", None), self.paths)
        posts = [body for path, body in self.paths if body is not None]
        context = {key: task()[key] for key in ("task_id", "session", "run_id", "node_id")}
        self.assertEqual(posts, [{"skill": "pick", "target": "mug", "context": context}])
        payload = self.chat.call_args_list[0].args[1]
        self.assertEqual(len(payload["tools"]), 12)
        system = payload["messages"][0]["content"]
        for term in (TASK, "left", REPORT):
            self.assertIn(term, system)
        self.assertNotIn("blue_table", system)
        self.assertNotIn("杯子", system)
        self.assertNotIn("mug", system)
        self.assertIn("杯子在白桌上", payload["messages"][1]["content"])
        self.assertEqual(sum(t["event"] == "observation" for t in self.events), 3)

    def test_text_may_be_corrected_once_but_cannot_trigger_another_action(self):
        result = self.execute(reply(), reply(report(success=False, failure_reason="够不到")))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failure_reason"], "够不到")
        self.assertEqual([t["function"]["name"] for t in self.chat.call_args.args[1]["tools"]], [REPORT])
        for second in [reply(), reply(call("release"))]:
            result = self.execute(reply(), second)
            self.assertFalse(result["success"])
            self.assertEqual(self.chat.call_count, 2)
        self.assertFalse(any(body for _, body in self.paths))

    def test_decision_records_usage_without_message_content(self):
        response = reply(report())
        response["usage"] = {"prompt_tokens_details": {"cached_tokens": 14}, "completion_tokens": 33,
                             "prompt_tokens": 15, "total_tokens": 49,
                             "completion_tokens_details": None, "other": "private-metadata"}
        self.assertTrue(self.execute(response)["success"])
        results = [e for e in self.events if e["event"] == "model_result"]
        self.assertEqual(len(results), 1)
        info = results[0]
        self.assertEqual((info["component"], info["step"], info["cache_hit_tokens"], info["completion_tokens"]),
                         ("agent", 1, 14, 33))
        self.assertGreaterEqual(info["duration_ms"], 0)
        self.assertEqual(info.get("total_tokens"), 49)
        self.assertNotIn("private-metadata", str(info))
        self.assertNotIn("choices", info)

    def test_failed_model_request_records_elapsed_time(self):
        from robot_agent.model_transport import ModelError
        self.assertFalse(self.execute(ModelError("VLM 连接失败"))["success"])
        results = [e for e in self.events if e["event"] == "model_result"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "failed")
        self.assertGreaterEqual(results[0]["duration_ms"], 0)

    def test_invalid_foreign_or_multiple_reports_cannot_end_in_success_or_move(self):
        for calls in [(report(task_id="stale"),), (report(success=1),), (report(success=False),),
                      (report(success=True, failure_reason="失败"),), (report(robot_id="right"),),
                      (report() | {"type": "invalid"},), (report() | {"id": " "},),
                      (report(), call("release")), (report(), report())]:
            with self.subTest(calls=calls):
                result = self.execute(reply(*calls))
                self.assertEqual(result["status"], "failed")
                self.assertFalse(result["success"])
        self.assertFalse(any(body for _, body in self.paths))

    def test_simulator_restart_during_model_decision_rejects_stale_success(self):
        def responses():
            self.session = "restarted"
            yield reply(report())

        with patch.object(RobotClient, "_request", autospec=True, side_effect=self.request), \
                patch("robot_agent.loop.post_chat", side_effect=responses()):
            result = self.worker.run(task(), self.cancel, None, self.events.append)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(any(e["event"] == "task_report" for e in self.events))

    def test_operator_cancelled_action_never_reaches_another_tool_decision(self):
        with patch.object(RobotClient, "run_tool", return_value={"status": "cancelled"}) as action:
            result = self.execute(reply(call("release")), reply(report()))
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.chat.call_count, 1)
        action.assert_called_once()

    def test_cancel_mismatch_and_lost_ack_never_replay(self):
        self.assertFalse(self.execute(assignment=task("right"))["success"])
        self.assertFalse(self.execute(assignment={**task(), "session": "old"})["success"])
        self.cancel.set()
        self.assertEqual(self.execute()["status"], "cancelled")
        self.assertFalse(self.chat.called)
        self.cancel.clear()
        with patch.object(RobotClient, "run_tool", return_value={"status": "unknown"}) as action:
            self.assertEqual(self.execute(reply(call("release")))["status"], "unknown")
            action.assert_called_once()

    def test_timeout_of_acknowledged_action_only_requests_stop_for_that_id(self):
        client = RobotClient("http://sim/robots/left", cameras=("head",), skills={"release"},
                             context={"task_id": TASK})
        with patch.object(client, "_request", return_value=(202, {}, b"{}")) as request:
            self.assertEqual(client._poll(ACTION, 0)["status"], "unknown")
        self.assertEqual(request.call_args.args[0], f"/actions/{ACTION}/cancel")

    def test_foreign_context_does_not_poll_cancel_or_claim_a_robot_action(self):
        client = RobotClient("http://sim/robots/left", cameras=("head",), skills={"release"},
                             context={"task_id": TASK})
        row = {"id": ACTION, "request": {"context": {"task_id": "foreign"}}, "status": "succeeded"}
        with patch.object(client, "_request", return_value=(202, {}, json.dumps(row).encode())) as request:
            self.assertEqual(client.run_tool("release", {})["status"], "unknown")
            request.assert_called_once()

    def test_unconfirmed_execution_takes_precedence_over_archive_errors(self):
        class BrokenArchive:
            def append(self, message, step, *, images=None):
                if message["role"] == "tool":
                    raise OSError("disk full")

        with patch.object(RobotClient, "run_tool", return_value={"status": "unknown"}):
            result = self.execute(reply(call("release")), archive=BrokenArchive())
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["success"])

    def test_two_workers_do_not_share_task_ids_or_observations(self):
        barrier = threading.Barrier(2, timeout=5)

        def provider(url, payload, key, timeout, cancel_requested, *, trust_env):
            barrier.wait()
            schema = next(t["function"]["parameters"] for t in payload["tools"]
                          if t["function"]["name"] == REPORT)
            return reply(report(task_id=schema["properties"]["task_id"]["enum"][0]))

        with patch.object(RobotClient, "_request", autospec=True, side_effect=self.request), \
                patch("robot_agent.loop.post_chat", side_effect=provider), ThreadPoolExecutor(2) as pool:
            work = [pool.submit(worker(self.scene, robot).run, task(robot, uid), threading.Event(), None,
                                self.events.append) for robot, uid in [("left", TASK), ("right", "2" * 32)]]
            results = [future.result() for future in work]
        self.assertEqual([r["task_id"] for r in results], [TASK, "2" * 32])
        self.assertTrue(all(r["success"] for r in results))
        self.assertEqual({path for path, _ in self.paths if path.endswith("head")},
                         {"http://sim/robots/left/cameras/head", "http://sim/robots/right/cameras/head"})
