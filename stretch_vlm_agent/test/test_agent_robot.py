"""Robot bridge contract tests using a disposable HTTP server."""
import json
import threading
import unittest
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agent.robot_client import RobotClient


ID = "0" * 32
NOW = "2026-12-02T10:00:00.500+00:00"
BEFORE = "2026-12-02T10:00:00.000+00:00"
JPEG = b"\xff\xd8mock\xff\xd9"


@contextmanager
def service(replies):
    calls = Counter()
    posted = []
    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            calls[self.path] += 1
            if self.command == "POST":
                posted.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = replies(self.path, calls[self.path])
            if reply is None:
                self.close_connection = True
                return
            code, headers, payload = reply
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = handle_request
        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    th.start()
    try:
        client = RobotClient(f"http://127.0.0.1:{server.server_port}", request_timeout=.2,
                             action_timeout=.12, frame_timeout=.35, poll_interval=.005)
        yield client, calls, posted
    finally:
        server.shutdown()
        server.server_close()
        th.join()


def ok(data):
    return 200, {}, data


def image(sample, at=NOW):
    return 200, {"Content-Type": "image/jpeg", "X-Sample-Id": str(sample),
                 "X-Captured-At": at}, JPEG


class RobotClientTests(unittest.TestCase):
    def test_fresh_pair_and_no_ground_truth_lookup(self):
        def reply(path, n):
            if path == "/status":
                return ok({"ready": True, "state": {"session": "s"}})
            if path == "/cameras/head":
                return image(1, BEFORE) if n == 1 else image(3)
            if path == "/cameras/wrist":
                return image(2) if n == 1 else image(3)
            raise AssertionError(path)
        with service(reply) as (client, calls, _):
            pair = client.observe(after=BEFORE)
            self.assertEqual(pair["session"], "s")
            self.assertEqual(pair["head"]["sample_id"], 3)
            self.assertEqual(pair["wrist"]["sample_id"], 3)
            self.assertEqual(pair["head"]["data"], JPEG)
            self.assertEqual(pair["errors"], {})
            self.assertGreaterEqual(calls["/cameras/head"], 2)

    def test_observe_again_waits_for_new_samples_and_resets_on_new_session(self):
        source = {"session": "first", "head": 50, "wrist": 50}
        def reply(path, n):
            if path == "/status":
                return ok({"ready": True, "state": {"session": source["session"]}})
            return image(source[path.rsplit("/", 1)[1]])
        with service(reply) as (client, _, _):
            first = client.observe()
            self.assertEqual(first["head"]["sample_id"], 50)
            source["head"] = 51
            partial = client.observe()
            self.assertEqual(partial["head"]["sample_id"], 51)
            self.assertIsNone(partial["wrist"])
            self.assertIn("wrist", partial["errors"])
            no_change = client.observe()
            self.assertIsNone(no_change["head"])
            self.assertIsNone(no_change["wrist"])
            source.update(session="second", head=1, wrist=1)
            fresh = client.observe()
            self.assertEqual(fresh["session"], "second")
            self.assertEqual((fresh["head"]["sample_id"], fresh["wrist"]["sample_id"]), (1, 1))

    def test_one_missing_or_stale_camera_never_fakes_a_pair(self):
        for bad in [(503, {}, {"error": "wrist unavailable"}), image(1, BEFORE)]:
            def reply(path, n):
                if path == "/status":
                    return ok({"ready": True, "state": {"session": "s"}})
                return image(4) if path.endswith("/head") else bad
            with self.subTest(bad=bad), service(reply) as (client, _, _):
                pair = client.observe(after=BEFORE)
                self.assertIsNone(pair["wrist"])
                self.assertIsNotNone(pair["head"])
                self.assertIn("wrist", pair["errors"])

    def test_mismatched_frames_tagged_and_session_change_discards_frames(self):
        for restart in (True, False):
            def reply(path, n):
                if path == "/status":
                    return ok({"ready": True, "state": {"session": str(n if restart else 1)}})
                return image(10 if path.endswith("/head") else 11)
            with self.subTest(restart=restart), service(reply) as (client, _, _):
                pair = client.observe()
                if restart:
                    self.assertIsNone(pair["head"])
                    self.assertIsNone(pair["wrist"])
                else:
                    self.assertEqual([pair[k]["sample_id"] for k in ("head", "wrist")], [10, 11])

    def test_base_adjustments_return_measured_feedback_to_agent(self):
        pose = [0.19, -0.3, 0.42]
        cases = [
            ("move_base", {"distance_m": -.10}, {"actual_distance_m": -.099}),
            ("rotate_base", {"angle_deg": 10}, {"actual_angle_deg": 9.9}),
        ]
        for name, args, measured in cases:
            feedback = {**measured, "base_xy_yaw": pose}
            def reply(path, n):
                if path == "/actions":
                    return 202, {}, {"id": ID}
                self.assertEqual(path, "/actions/" + ID)
                return ok({"id": ID, "status": "succeeded", "ended_at": NOW, "result": {
                    "api_result": {**feedback, "irrelevant_debug_key": 1},
                }})
            with self.subTest(skill=name), service(reply) as (client, _, posted):
                result = client.run_tool(name, args)
                self.assertEqual(result["status"], "succeeded")
                self.assertEqual(result["feedback"], feedback)
                self.assertEqual(result["ended_at"], NOW)
                self.assertEqual(posted, [{"skill": name, **args}])

    def test_poll_failure_recovered_without_replaying_action(self):
        def reply(path, n):
            if path == "/actions":
                return 202, {}, {"id": ID}
            if path == "/actions/" + ID:
                if n == 1:
                    return 503, {}, {}
                return ok({"id": ID, "status": "succeeded", "ended_at": NOW,
                           "result": {"steps": 11, "api_result": {"pan_deg": 25, "tilt_deg": 5}}})
            raise AssertionError(path)
        for skill, args in (("look", {"pan_deg": 25}), ("look_at_gripper", {})):
            with self.subTest(skill=skill), service(reply) as (client, calls, posted):
                result = client.run_tool(skill, args)
                self.assertEqual(result["status"], "succeeded")
                self.assertEqual(result["action_id"], ID)
                self.assertEqual(result["ended_at"], NOW)
                self.assertEqual(result["feedback"], {"pan_deg": 25, "tilt_deg": 5})
                self.assertEqual(posted, [{"skill": skill, **args}])
                self.assertEqual(calls["/actions/" + ID], 2)

    def test_uncertain_submit_or_poll_does_not_retry_motion(self):
        for acknowledged in (False, True):
            def reply(path, n):
                if path == "/actions":
                    return (202, {}, {"id": ID}) if acknowledged else None
                return ok({"id": ID, "status": "running"})
            with self.subTest(acknowledged=acknowledged), service(reply) as (client, calls, _):
                result = client.run_tool("release", {})
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(calls["/actions"], 1)
                if acknowledged:
                    self.assertEqual(result["action_id"], ID)

    def test_cancellation_before_dispatch_makes_no_request(self):
        event = threading.Event()
        event.set()
        with service(lambda *_: None) as (client, calls, _):
            client.set_cancel_event(event)
            self.assertEqual(client.run_tool("move_base", {"distance_m": .1})["status"], "cancelled")
            self.assertFalse(calls)

    def test_cancellation_in_flight_targets_only_acknowledged_action(self):
        path = "/actions/" + ID
        for completed_first in (False, True):
            event = threading.Event()
            def reply(url, n):
                if url == "/actions":
                    event.set()  # Cancellation races with the action acknowledgement.
                    return 202, {}, {"id": ID}
                if url == path + "/cancel":
                    if completed_first:
                        return 409, {}, {"error": "Already complete"}
                    if n == 1:
                        return None  # Lost response, retry the same ID.
                    return 202, {}, {"id": ID, "status": "cancelling"}
                self.assertEqual(url, path)
                status = "succeeded" if completed_first else ("cancelling" if n == 1 else "cancelled")
                return ok({"id": ID, "status": status, "ended_at": NOW})
            with self.subTest(completed_first=completed_first), service(reply) as (client, calls, _):
                client.action_timeout = 2
                client.set_cancel_event(event)
                result = client.run_tool("rotate_base", {"angle_deg": 10})
                self.assertEqual(result["status"], "succeeded" if completed_first else "cancelled")
                self.assertEqual(result["action_id"], ID)
                self.assertEqual(calls["/actions"], 1)
                self.assertEqual(calls[path + "/cancel"], 1 if completed_first else 2)

    def test_pose_is_read_only_and_unsupported_operation_never_sent(self):
        with service(lambda path, _: ok({"id": "robot_1", "frame": "world", "yaw_rad": 1})) as (client,calls,_):
            self.assertEqual(client.run_tool("get_robot_pose", {})["status"], "succeeded")
            self.assertEqual(client.run_tool("reset", {})["status"], "failed")
            self.assertEqual(client.run_tool("release", {"skill": "look"})["status"], "failed")
            self.assertEqual(dict(calls), {"/robot/pose": 1})
