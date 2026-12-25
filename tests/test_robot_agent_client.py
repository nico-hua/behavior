"""Frame freshness, scene isolation and action acknowledgement for fleet clients."""
from email.message import Message
import json
import threading
import unittest
from unittest.mock import patch

from robot_agent.robot_client import RobotClient
from tests.agent_fixtures import task


def response(payload, code=200):
    return code, {}, json.dumps(payload).encode()


def frame(sample, captured_at="2026-01-01T00:00:02Z"):
    headers = Message()
    headers["Content-Type"] = "image/jpeg"
    headers["X-Sample-Id"] = str(sample)
    headers["X-Captured-At"] = captured_at
    return 200, headers, b"\xff\xd8mock\xff\xd9"


class RobotClientTests(unittest.TestCase):
    def setUp(self):
        self.context = {key: task()[key] for key in ("task_id", "session", "run_id", "node_id")}
        self.client = RobotClient("http://sim/robots/left", cameras=("front", "side"), skills={"release"},
                                  context=self.context, frame_timeout=.1, poll_interval=.005)

    def test_retries_until_both_cameras_are_newer_than_action(self):
        status = response({"ready": True, "state": {"session": "demo"}})
        ended = "2026-01-01T00:00:01Z"
        replies = [status, frame(3, ended), frame(4), status, status, frame(5), frame(5), status]
        with patch.object(self.client, "_request", side_effect=replies):
            pair = self.client.observe(after=ended)
        self.assertEqual([pair[name]["sample_id"] for name in self.client.cameras], [5, 5])
        self.assertEqual(pair["errors"], {})

    def test_previous_sample_is_never_reused_and_restart_resets_sample_ids(self):
        session = "demo"
        samples = {"front": 50, "side": 50}

        def request(path, *, deadline):
            if path == "/status":
                return response({"ready": True, "state": {"session": session}})
            return frame(samples[path.split("/")[-1]])

        with patch.object(self.client, "_request", side_effect=request):
            self.assertEqual(self.client.observe()["front"]["sample_id"], 50)
            samples["front"] = 51
            partial = self.client.observe()
            self.assertEqual(partial["front"]["sample_id"], 51)
            self.assertIsNone(partial["side"])
            self.assertIn("side", partial["errors"])
            session = "restarted"
            samples = {"front": 1, "side": 1}
            fresh = self.client.observe()
            self.assertEqual(fresh["session"], session)
            self.assertEqual(fresh["side"]["sample_id"], 1)

    def test_frames_discarded_when_scene_changes_during_capture(self):
        status = 0

        def request(path, *, deadline):
            nonlocal status
            if path == "/status":
                status += 1
                return response({"ready": True, "state": {"session": str(status)}})
            return frame(1)

        with patch.object(self.client, "_request", side_effect=request):
            sample = self.client.observe()
        self.assertFalse(sample["session"])
        self.assertTrue(all(sample[name] is None for name in self.client.cameras))

    def test_interrupted_poll_recovers_without_resubmitting_motion(self):
        action = {"id": "a" * 32, "request": {"skill": "release", "context": self.context}}
        replies = [response(action, 202), ConnectionError(), response(dict(action, status="succeeded"))]
        with patch.object(self.client, "_request", side_effect=replies) as request:
            result = self.client.run_tool("release", {})
        self.assertEqual(result["status"], "succeeded")
        path = "/actions/" + action["id"]
        self.assertEqual([c.args[0] for c in request.call_args_list], ["/actions", path, path])

    def test_lost_cancellation_reply_retries_only_the_acknowledged_id(self):
        stop = threading.Event()
        self.client.set_cancel_event(stop)
        action = {"id": "b" * 32, "request": {"skill": "release", "context": self.context}}

        def replies():
            stop.set()
            yield response(action, 202)
            yield ConnectionError()
            yield response(dict(action, status="cancelling"), 202)
            yield response(dict(action, status="cancelled"))

        with patch.object(self.client, "_request", side_effect=replies()) as request:
            result = self.client.run_tool("release", {})
        self.assertEqual(result["status"], "cancelled")
        path = "/actions/" + action["id"]
        self.assertEqual([c.args[0] for c in request.call_args_list],
                         ["/actions", path + "/cancel", path + "/cancel", path])
