import base64
import copy
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from agent import loop as agent_loop


class Robot:
    def __init__(self):
        self.after = []
        self.calls = []
        self.status = "succeeded"

    def observe(self, after=None):
        self.after.append(after)
        idx = len(self.after)
        return {"session": "test", "head": {"sample_id": idx, "captured_at": f"t{idx}", "data": b"head"},
                "wrist": {"sample_id": idx, "captured_at": f"t{idx}", "data": b"wrist"}, "errors": {}}

    def run_tool(self, name, args):
        self.calls.append((name, args))
        return {"status": self.status, "action_id": "abc", "ended_at": "action-ended"}


def call(name, args, uid="call_1"):
    return {"id": uid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def tools(*calls):
    return {"role": "assistant", "content": None, "tool_calls": list(calls), "reasoning_content": "private"}


def final(content="完成"):
    return {"role": "assistant", "content": content}


class MemoryArchive:
    def __init__(self):
        self.records = []

    def append(self, message, step, *, images=None):
        self.records.append((step, copy.deepcopy(message), copy.deepcopy(images)))


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.robot = Robot()
        self.events = []
        self.config = SimpleNamespace(base_url="http://unused", model="test", api_key="secret",
                                      max_steps=3, task_timeout=90)

    def run_model(self, replies, archive=None):
        self.messages = []
        replies = iter(replies)
        def send(config, messages, timeout, cancel_requested):
            self.messages.append(json.loads(json.dumps(messages)))
            return next(replies)
        with patch.object(agent_loop, "_chat", side_effect=send):
            return agent_loop.run_task(self.config, self.robot, "看一下蓝桌", self.events.append, archive=archive)

    def test_tool_result_and_both_labeled_frames(self):
        result = self.run_model([tools(call("look", {"tilt_deg": -30})), final()])
        self.assertEqual(result, {"status": "succeeded", "answer": "完成"})
        self.assertEqual(self.robot.after, [None, "action-ended"])
        messages = self.messages[-1]
        self.assertEqual(messages[1], {"role": "user", "content": "看一下蓝桌"})
        self.assertEqual(messages[-2]["tool_call_id"], "call_1")
        self.assertEqual(messages[-3]["reasoning_content"], "private")
        action = json.loads(messages[-2]["content"])
        self.assertEqual(action["action_id"], "abc")
        self.assertNotIn("evidence_id", action)
        blocks = messages[-1]["content"]
        labels = [blocks[i-1]["text"] for i,b in enumerate(blocks) if b["type"]=="image_url"]
        self.assertIn("HEAD", labels[0])
        self.assertIn("WRIST", labels[1])
        self.assertNotIn("base64", json.dumps(self.events))
        self.assertNotIn("private", json.dumps(self.events))

    def test_observe_samples_only_once_and_multi_call_is_rejected(self):
        result = self.run_model([tools(call("pick", {"target":"can"}, "a"),
                                       call("release", {}, "b")),
                                 tools(call("observe", {}, "c")), final("已转头，能看到蓝桌。")])
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.robot.calls, [])
        self.assertEqual(len(self.robot.after), 3)
        self.assertEqual([m["tool_call_id"] for m in self.messages[1] if m["role"]=="tool"], ["a","b"])

    def test_plain_final_returns_original_answer_without_tools(self):
        for answer in ("头部画面里能看到桌子。", "没有找到目标。", '{"status":"incomplete","answer":"用户要求的 JSON"}'):
            with self.subTest(answer=answer):
                result = self.run_model([final(answer)])
                self.assertEqual(result, {"status": "succeeded", "answer": answer})
                self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.robot.calls, [])

    def test_cancel_while_waiting_for_model_preserves_reply_without_acting(self):
        cancelled = threading.Event()
        self.robot.cancel_requested = cancelled.is_set
        archive = MemoryArchive()
        reply = tools(call("release", {}))
        def send(*_):
            cancelled.set()
            return reply
        with patch.object(agent_loop, "_chat", side_effect=send):
            result = agent_loop.run_task(self.config, self.robot, "放开", self.events.append, archive)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(archive.records[-1][1], reply)
        self.assertEqual(self.robot.calls, [])
        self.assertEqual(len(self.robot.after), 1)

    def test_cancel_during_action_keeps_terminal_tool_message_and_skips_next_observation(self):
        cancelled = threading.Event()
        self.robot.cancel_requested = cancelled.is_set
        def stop(name, args):
            cancelled.set()
            return {"status": "cancelled", "action_id": "abc"}
        self.robot.run_tool = stop
        archive = MemoryArchive()
        result = self.run_model([tools(call("look", {"pan_deg": 30}))], archive)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(archive.records[-1][1]["role"], "tool")
        self.assertEqual(json.loads(archive.records[-1][1]["content"])["action_id"], "abc")
        self.assertEqual(len(self.robot.after), 1)

    def test_cancel_in_model_transport_ends_without_fabricating_an_assistant_reply(self):
        cancelled = threading.Event()
        self.robot.cancel_requested = cancelled.is_set
        def wait_for_model(url, payload, key, timeout, cancel_requested):
            cancelled.set()
            self.assertTrue(cancel_requested())
            raise agent_loop.ModelError("request interrupted")
        archive = MemoryArchive()
        with patch.object(agent_loop, "post_chat", side_effect=wait_for_model):
            result = agent_loop.run_task(self.config, self.robot, "观察", self.events.append, archive)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual([m["role"] for _, m, _ in archive.records], ["system", "user", "user"])
        self.assertEqual(self.robot.calls, [])

    def test_empty_reply_stops_once_without_confirmation(self):
        for content in ("", "   ", None, []):
            with self.subTest(content=content):
                result = self.run_model([final(content)])
                self.assertEqual(result["error"], "empty_final_response")
                self.assertEqual(result["status"], "incomplete")
                self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.robot.calls, [])

    def test_text_parts_are_returned_and_original_reply_is_archived(self):
        archive = MemoryArchive()
        reply = final([{"type": "text", "text": "没有看到"}, {"type": "text", "text": "目标。"}])
        result = self.run_model([reply], archive)
        self.assertEqual(result, {"status": "succeeded", "answer": "没有看到目标。"})
        self.assertEqual(archive.records[-1][1], reply)

    def test_budget_and_repeated_look_do_not_redispatch(self):
        self.config.max_steps = 1
        result = self.run_model([tools(call("look", {"pan_deg": 10})),tools(call("look", {"pan_deg": 20}, "d"))])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(self.robot.calls), 1)

    def test_unavailable_initial_images_prevent_blind_motion(self):
        self.robot.observe = lambda after=None: {"session":"test", "head":None, "wrist":None, "errors":{}}
        result = self.run_model([])
        self.assertEqual(result["error"], "initial_images_unavailable")
        self.assertEqual(self.robot.calls, [])

    def test_archive_preserves_full_conversation_and_original_camera_bytes(self):
        archive = MemoryArchive()
        replies = [tools(call("observe", {}, "first")), tools(call("look", {"pan_deg": 30}, "second")),
                   final("已转头，能看到蓝桌。")]
        result = self.run_model(replies, archive)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual([(s, m["role"]) for s, m, _ in archive.records],
                         [(0, "system"), (0, "user"), (0, "user"), (1, "assistant"), (1, "tool"),
                          (1, "user"), (2, "assistant"), (2, "tool"), (2, "user"), (3, "assistant")])
        initial, human = [m for _, m, _ in archive.records[:2]]
        self.assertEqual(initial, self.messages[0][0])
        self.assertEqual(human, self.messages[0][1])
        self.assertEqual(archive.records[-1][1], replies[-1])
        for idx, sample in ((2, 1), (5, 2), (8, 3)):
            _, msg, frames = archive.records[idx]
            self.assertEqual(frames, {2: ("head", b"head"), 4: ("wrist", b"wrist")})
            for i, (camera, data) in frames.items():
                self.assertIn(camera.upper(), msg["content"][i-1]["text"])
                self.assertIn(f"sample_id={sample}", msg["content"][i-1]["text"])
                self.assertEqual(msg["content"][i]["image_url"]["url"],
                                 "data:image/jpeg;base64," + base64.b64encode(data).decode())
        for req, res in ((3,4), (6,7)):
            msg, tool = archive.records[req][1], archive.records[res][1]
            self.assertEqual(msg["tool_calls"][0]["id"], tool["tool_call_id"])
            self.assertEqual(json.loads(tool["content"])["status"], "succeeded")
        self.assertFalse(any(b["type"] == "image_url" for b in self.messages[-1][2]["content"]))
        self.assertEqual(self.messages[-1][6]["tool_calls"], replies[1]["tool_calls"])

    def test_archive_links_remaining_camera_to_correct_content_block(self):
        original = self.robot.observe
        def wrist_only(after=None):
            observation = original(after)
            observation["head"] = None
            return observation
        self.robot.observe = wrist_only
        archive = MemoryArchive()
        self.run_model([final("已经观察了当前画面。")], archive)
        _, msg, frames = archive.records[2]
        self.assertIn("unavailable", msg["content"][1]["text"])
        self.assertIn("WRIST", msg["content"][2]["text"])
        self.assertEqual(frames, {3: ("wrist", b"wrist")})

    def test_archive_records_unknown_result_and_over_budget_request(self):
        self.robot.status = "unknown"
        archive = MemoryArchive()
        result = self.run_model([tools(call("pick", {"target":"can"}))], archive)
        self.assertEqual(result["error"], "unknown_action_result")
        self.assertEqual(archive.records[-1][1]["tool_call_id"], "call_1")
        self.assertEqual(json.loads(archive.records[-1][1]["content"])["status"], "unknown")
        self.config.max_steps = 0
        extra = tools(call("release", {}))
        archive = MemoryArchive()
        result = self.run_model([extra], archive)
        self.assertEqual(result["error"], "max_steps")
        self.assertEqual(archive.records[-1][1], extra)
        self.assertEqual(len(self.robot.calls), 1)

    def test_archive_records_received_reply_even_if_rejected_or_late(self):
        invalid = tools({"id":"", "type":"function", "function":{"name":"release","arguments":"{}"}})
        archive = MemoryArchive()
        self.assertEqual(self.run_model([invalid], archive)["status"], "failed")
        self.assertEqual(archive.records[-1][1], invalid)
        self.assertFalse(self.robot.calls)
        late = final("已经观察了当前画面。")
        archive = MemoryArchive()
        with patch.object(agent_loop.time, "monotonic", side_effect=[0, 1, 91]):
            self.assertEqual(self.run_model([late], archive)["error"], "task_timeout")
        self.assertEqual(archive.records[-1][1], late)

    def test_archive_keeps_partial_assistant_message_from_provider(self):
        archive = MemoryArchive()
        partial = {"role": "assistant", "content": "partial final answer"}
        response = {"choices": [{"finish_reason": "length", "message": partial}]}
        with patch.object(agent_loop, "post_chat", return_value=response):
            result = agent_loop.run_task(self.config, self.robot, "观察", self.events.append, archive)
        self.assertEqual(result["status"], "failed")
        self.assertIn("finish_reason=length", result["error"])
        self.assertEqual(archive.records[-1][1], partial)

    def test_provider_signals_tool_call_without_valid_calls(self):
        msg = {"role": "assistant", "content": "我会调用工具。", "tool_calls": []}
        response = {"choices": [{"finish_reason": "tool_calls", "message": msg}]}
        archive = MemoryArchive()
        with patch.object(agent_loop, "post_chat", return_value=response):
            result = agent_loop.run_task(self.config, self.robot, "观察", self.events.append, archive)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(archive.records[-1][1], msg)
        self.assertEqual(self.robot.calls, [])

    def test_archive_failure_stops_tool_before_robot_dispatch(self):
        class Broken(MemoryArchive):
            def append(self, message, step, *, images=None):
                if message["role"] == "assistant":
                    raise OSError("disk full")
                super().append(message, step, images=images)
        result = self.run_model([tools(call("release", {}))], Broken())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "message_archive_write_failed")
        self.assertFalse(self.robot.calls)

    def test_archive_failure_after_action_retains_simulator_action_id(self):
        class Broken(MemoryArchive):
            def append(self, message, step, *, images=None):
                if message["role"] == "tool":
                    raise OSError("disk full")
                super().append(message, step, images=images)
        result = self.run_model([tools(call("pick", {"target": "can"}))], Broken())
        self.assertEqual(result["error"], "message_archive_write_failed")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.robot.calls, [("pick", {"target": "can"})])
        notes = [note for note in self.events if note["event"] == "tool_result"]
        self.assertEqual([note["action_id"] for note in notes], ["abc"])

    def test_actual_http_transport_accepts_images_tools_and_readable_error(self):
        received = []
        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, self.headers["Authorization"], data))
                if self.headers["Authorization"] != "Bearer secret":
                    self.send_error(401)
                    return
                reply = {"choices":[{"finish_reason":"stop","message":final("已经观察了当前画面。")}]}
                raw = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        server = HTTPServer(("127.0.0.1",0),Provider)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            self.config.base_url = f"http://127.0.0.1:{server.server_port}/v1"
            result = agent_loop.run_task(self.config, self.robot, "看蓝桌", self.events.append)
            self.assertEqual(result["status"], "succeeded")
            path, auth, data = received[0]
            self.assertEqual(path,"/v1/chat/completions")
            self.assertEqual(auth,"Bearer secret")
            self.assertCountEqual(
                [entry["function"]["name"] for entry in data["tools"]],
                ["observe", "get_robot_pose", "look", "look_at_gripper", "navigate", "move_base", "rotate_base",
                 "pick", "place_on", "place_in", "release"],
            )
            self.assertEqual(sum(x["type"]=="image_url" for x in data["messages"][-1]["content"]),2)
            self.config.api_key = "do-not-print-super-secret"
            result = agent_loop.run_task(self.config,self.robot,"检查模型授权",self.events.append)
            self.assertIn("401",result["error"])
            self.assertNotIn(self.config.api_key,json.dumps(result))
        finally:
            server.shutdown()
            worker.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
