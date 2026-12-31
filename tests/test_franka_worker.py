"""Mixed robot profiles, tool admission and single-camera fleet assignments."""
from email.message import Message
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from behavior_runtime.config import Layout, load_scene
from behavior_runtime.runtime import make_workers
from robot_agent.skills import validate_arguments, validate_skills
from robot_agent.archive import MessageArchive
from robot_agent.config import AgentConfig
from robot_agent.robot_client import RobotClient
from tests.agent_fixtures import call, reply, report, task


SCENE = Path(__file__).resolve().parents[1] / "configs/scenes/high_shelf_transfer.yaml"
ARM = "franka_1"
MOBILE = "stretch_1"
GOAL = {"object": "water_bottle", "target": "handoff_table"}


class FrankaWorkerTests(unittest.TestCase):
    def setUp(self):
        self.scene = load_scene(SCENE)
        self.workers = make_workers(self.scene, AgentConfig("http://vlm", "test", "secret"), "http://sim")

    def test_archive_preserves_configured_camera_name_and_rejects_unsafe_paths(self):
        message = {"role": "user", "content": [{"type": "image_url",
                   "image_url": {"url": "data:image/jpeg;base64,YWJj"}}]}
        with TemporaryDirectory() as root:
            archive = MessageArchive(Path(root) / "node", "")
            archive.append(message, 0, images={0: ("workcell_1", b"abc")})
            self.assertEqual((archive.images / "000001-workcell_1.jpg").read_bytes(), b"abc")
            with self.assertRaises(ValueError):
                archive.append(message, 1, images={0: ("../workcell", b"abc")})

    def test_workspace_in_prompt_but_not_og_and_scoped_tools(self):
        context = self.scene.context({"robots": {k: {} for k in self.workers}, "objects": []})
        for robot in context["robots"]:
            worker = self.workers[robot["id"]]
            tools = {t["function"]["name"]: t["function"]["parameters"] for t in worker.tools}
            self.assertEqual(set(tools["place_on"]["properties"]["target"]["enum"]),
                             set(robot["workspace"]["reachable_surfaces"]))
            if robot["id"] == ARM:
                self.assertEqual(worker.cameras, ("wrist",))
                self.assertIn("Franka", worker.system)
                self.assertNotIn("navigate", tools)
                self.assertNotIn("destination_table", tools["look_at"]["properties"]["target"]["enum"])
            else:
                self.assertEqual(worker.cameras, ("head", "wrist"))
                self.assertIn("navigate", tools)
                self.assertNotIn("retract", tools)
        for robot in self.scene.og_config()["robots"]:
            self.assertNotIn("workspace", robot)

    def test_validation_of_workspace_and_driver_contract(self):
        for targets in [["water_bottle"], ["missing"], ["high_shelf", "high_shelf"]]:
            layout = self.scene.resolved()["layout"]
            layout["robots"][0]["workspace"]["reachable_surfaces"] = targets
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                Layout.model_validate(layout)
        validate_skills(self.scene.profiles["franka"]["skills"], "franka")
        with self.assertRaises(ValueError):
            validate_skills(self.scene.profiles["stretch"]["skills"], "franka")
        for rid, skill, args in [(ARM, "look_at", {"target": "destination_table"}),
                                 (ARM, "place_on", dict(GOAL, target="destination_table")),
                                 (MOBILE, "place_on", dict(GOAL, target="high_shelf")),
                                 (ARM, "navigate", {"target": "handoff_table"}),
                                 (MOBILE, "get_gripper_state", {})]:
            with self.subTest(rid=rid, skill=skill), self.assertRaises(ValueError):
                validate_arguments(self.scene, self.scene.robots[rid]["type"], skill, args, robot_id=rid)

    def test_wrist_only_sequence_and_gripper_feedback_are_archived(self):
        commands, events = [], []
        frames = []
        feedback = {"held_object": GOAL["object"], "gripper_open": False}

        def request(client, path, *, deadline, body=None):
            self.assertEqual(client.base_url, "http://sim/robots/" + ARM)
            if path == "/status":
                payload = {"ready": True, "state": {"session": "demo"}}
            elif path == "/cameras/wrist":
                frames.append(path)
                headers = Message()
                headers["Content-Type"] = "image/jpeg"
                headers["X-Sample-Id"] = str(len(frames))
                headers["X-Captured-At"] = "2026-01-01T00:00:01+00:00"
                return 200, headers, b"\xff\xd8mock\xff\xd9"
            elif path == "/actions":
                commands.append(body)
                return 202, {}, json.dumps({"id": f"{len(commands):032x}", "request": body}).encode()
            else:
                self.assertEqual(path, f"/actions/{len(commands):032x}")
                payload = {"id": f"{len(commands):032x}", "request": commands[-1], "status": "succeeded",
                           "ended_at": "2026-01-01T00:00:00+00:00",
                           "result": {"api_result": feedback if commands[-1]["skill"] == "get_gripper_state" else {}}}
            return 200, {}, json.dumps(payload).encode()

        operations = [("look_at", {"target": "high_shelf"}), ("pick", {"target": GOAL["object"]}),
                      ("get_gripper_state", {}), ("place_on", GOAL), ("retract", {})]
        responses = [reply(call(name, name, **args)) for name, args in operations] + [reply(report())]
        assignment = dict(task(ARM), description="将高架（high_shelf）上的水瓶（water_bottle）放到蓝桌（handoff_table）。")
        with TemporaryDirectory() as root, patch.object(RobotClient, "_request", autospec=True, side_effect=request), \
                patch("robot_agent.loop.post_chat", side_effect=responses):
            archive = MessageArchive(Path(root) / "node", "secret")
            result = self.workers[ARM].run(assignment, threading.Event(), archive, events.append)
            messages = [json.loads(line) for line in archive.log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(list(archive.images.glob("*-wrist.jpg"))), len(operations) + 1)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual([r["skill"] for r in commands], [name for name, _ in operations])
        self.assertEqual(len(frames), len(operations) + 1)
        received = json.loads(messages[1]["content"])
        self.assertEqual(received["description"], assignment["description"])
        self.assertNotIn("context", received)
        self.assertNotIn("placement", received)
        tool_result = next(m for m in messages if m.get("tool_call_id") == "get_gripper_state")
        self.assertEqual(json.loads(tool_result["content"])["feedback"], feedback)
        self.assertTrue(all("head" not in event for event in events if event["event"] == "observation"))
        self.assertNotIn("HEAD", str(messages))
