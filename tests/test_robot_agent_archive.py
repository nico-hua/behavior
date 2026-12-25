"""Fleet transcripts preserve original images and redact sensitive message fields."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from behavior_runtime.config import load_scene
from robot_agent import archive
from robot_agent.config import AgentConfig
from robot_agent.robot_client import RobotClient
from robot_agent.worker import VLMWorker
from tests.agent_fixtures import call, reply, task


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.key = "test-provider-key"
        self.archive = archive.MessageArchive(Path(temp.name) / "task", self.key)

    def test_sensitive_fields_removed_from_nested_messages(self):
        self.archive.append({"role": "user", "content": self.key}, 0)
        self.archive.append({"role": "assistant", "content": None, "reasoning_content": "private",
                             "tool_calls": [call("inspect", argument=self.key)]}, 1)
        self.archive.append({"role": "tool", "tool_call_id": "call",
                             "content": "data:image/jpeg;base64,YWJj"}, 1)
        raw = self.archive.log.read_text(encoding="utf-8")
        for value in (self.key, "private", "reasoning_content", "data:image/jpeg"):
            self.assertNotIn(value, raw)
        self.assertIn("[redacted]", raw)
        self.assertIn("[image]", raw)

    def test_failed_second_image_rolls_back_entire_observation(self):
        self.archive.append({"role": "system", "content": "keep"}, 0)
        previous = self.archive.log.read_bytes()
        block = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,YWJj"}}
        message = {"role": "user", "content": [block, block]}
        images = {0: ("front", b"abc"), 1: ("side", b"abc")}
        write = archive._write_new

        def fail_second(path, data):
            if path.name.endswith("-side.jpg"):
                raise OSError("disk full")
            write(path, data)

        with patch.object(archive, "_write_new", side_effect=fail_second), self.assertRaises(OSError):
            self.archive.append(message, 1, images=images)
        self.assertEqual(self.archive.log.read_bytes(), previous)
        self.assertEqual(list(self.archive.images.iterdir()), [])
        self.archive.append(message, 1, images=images)
        self.assertEqual(self.archive.seq, 2)
        self.assertEqual(len(list(self.archive.images.iterdir())), 2)


class WorkerArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config = AgentConfig("http://vlm", "test", "test-key")
        self.archive = archive.MessageArchive(Path(temp.name) / "task", config.api_key)
        self.worker = VLMWorker("robot_1", load_scene(), config, "http://sim")
        self.observation = {"session": "demo", "head": None, "errors": {"head": "unavailable"},
                            "wrist": {"data": b"original", "sample_id": 3, "captured_at": "2026-01-01T00:00:00Z"}}

    def expect_no_action(self, response):
        with patch.object(RobotClient, "observe", return_value=self.observation), \
                patch.object(RobotClient, "run_tool") as action, \
                patch("robot_agent.loop.post_chat", return_value=response) as model:
            result = self.worker.run(task("robot_1"), threading.Event(), self.archive, lambda event: None)
        action.assert_not_called()
        self.assertEqual(result["status"], "failed")
        return model

    def test_no_camera_frames_prevents_blind_motion(self):
        self.observation["wrist"] = None
        self.expect_no_action(reply(call("release"))).assert_not_called()

    def test_failed_decision_archive_stops_before_actuation(self):
        append = self.archive.append

        def fail_on_decision(message, step, *, images=None):
            if message["role"] == "assistant":
                raise OSError("disk full")
            append(message, step, images=images)

        with patch.object(self.archive, "append", side_effect=fail_on_decision):
            self.expect_no_action(reply(call("release"))).assert_called_once()

    def test_partial_provider_reply_is_archived_without_executing_its_action(self):
        partial = reply(call("release"))
        partial["choices"][0]["finish_reason"] = "length"
        self.expect_no_action(partial).assert_called_once()
        rows = [json.loads(line) for line in self.archive.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["tool_calls"], [call("release")])
        images = [block for block in rows[-2]["content"] if block["type"] == "image_path"]
        self.assertEqual([image["camera"] for image in images], ["wrist"])
        self.assertEqual((self.archive.directory / images[0]["path"]).read_bytes(), b"original")
