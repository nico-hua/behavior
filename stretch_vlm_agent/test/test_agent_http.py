from contextlib import closing
import http.client
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from api.tasks import create_server


class AgentHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = SimpleNamespace(configured=True, model="test-model", api_key="secret-api-key", port=0,
                                   robot_url="unused", runs_dir=Path(self.tmp.name))
        self.done = threading.Event()

    def start(self, runner):
        srv = create_server(self.cfg, runner=runner, robot_factory=lambda _: object())
        self.port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(self.done.set)

    def request(self, method, path, obj=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.request(method, path, body=None if obj is None else json.dumps(obj),
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def test_single_active_slot_trace_result_and_redaction(self):
        def run(cfg, robot, instruction, emit):
            emit({"event": "observation", "step": 1, "head": {"sample_id": 7, "data": b"raw"},
                  "api_key": cfg.api_key, "raw_image": "sensor-pixels"})
            self.done.wait(3)
            return {"status": "succeeded", "answer": instruction}

        self.start(run)
        health = self.request("GET", "/health")[1]
        self.assertTrue(health["configured"])
        self.assertNotIn(self.cfg.api_key, str(health))
        code, task = self.request("POST", "/tasks", {"task": "观察蓝桌"})
        self.assertEqual(code, 202)
        self.assertEqual(self.request("POST", "/tasks", {"task": "second"})[0], 409)
        self.done.set()
        for _ in range(100):
            result = self.request("GET", "/tasks/"+task["id"])[1]
            if result["status"] == "succeeded":
                break
            time.sleep(.01)
        self.assertEqual(result["answer"], "观察蓝桌")
        self.assertEqual(self.request("POST", "/tasks/" + task["id"] + "/cancel")[0], 409)
        self.assertEqual(result["steps"][0]["head"], {"sample_id": 7})
        self.assertNotIn(self.cfg.api_key, str(result))
        self.assertNotIn("sensor-pixels", str(result))

    def test_missing_key_invalid_requests_and_unknown_task(self):
        self.cfg.configured = False
        self.start(None)
        self.assertFalse(self.request("GET", "/health")[1]["configured"])
        self.assertEqual(self.request("POST", "/tasks", {"task": "run"})[0], 503)
        self.assertEqual(self.request("POST", "/tasks", {"task": " "})[0], 400)
        self.assertEqual(self.request("POST", "/tasks", {"task": "x", "extra": 1})[0], 400)
        self.assertEqual(self.request("GET", "/tasks/" + "0"*32)[0], 404)

    def test_new_task_exposes_live_message_log(self):
        saved = threading.Event()

        def run(config, robot, instruction, emit, *, archive):
            archive.append({"role": "user", "content": instruction}, 0)
            saved.set()
            self.done.wait(3)
            return {"status": "succeeded", "answer": "已观察"}

        with patch("agent.loop.run_task", new=run):
            self.start(None)
            code, receipt = self.request("POST", "/tasks", {"task": "查看工作区"})
            self.assertEqual(code, 202)
            self.assertEqual(receipt.get("message_log"), receipt["id"] + "/messages.jsonl")
            path = self.cfg.runs_dir / receipt["message_log"]
            self.assertTrue(path.is_file())
            self.assertTrue((path.parent / "images").is_dir())
            self.assertTrue(saved.wait(2))
            status, row = self.request("GET", "/tasks/" + receipt["id"])
            self.assertEqual(status, 200)
            self.assertEqual(row["message_log"], receipt["message_log"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["content"], "查看工作区")

    def test_unwritable_archive_refuses_submission_before_robot_runs(self):
        ran = threading.Event()
        self.start(lambda *_: ran.set())
        fixed = SimpleNamespace(hex="b"*32)
        existing = self.cfg.runs_dir / fixed.hex
        existing.write_bytes(b"existing")
        with patch("agent.tasks.uuid.uuid4", return_value=fixed):
            code, reply = self.request("POST", "/tasks", {"task": "run"})
        self.assertEqual(code, 503)
        self.assertIn("archive", reply["error"].lower())
        self.assertEqual(existing.read_bytes(), b"existing")
        self.assertFalse(ran.is_set())
        self.assertFalse(self.request("GET", "/health")[1]["busy"])

    def test_restart_marks_unfinished_without_execution(self):
        server = create_server(self.cfg, runner=lambda *_: None, robot_factory=lambda _: object())
        server.server_close()
        uid = "a"*32
        with closing(sqlite3.connect(self.cfg.runs_dir/"tasks.sqlite3")) as db, db:
            db.execute("INSERT INTO tasks(id,task,status,created_at) VALUES (?,?,?,?)",
                       (uid, "look", "running", "then"))
        self.start(lambda *_: self.fail("Unexpected replay"))
        code, row = self.request("GET", "/tasks/"+uid)
        self.assertEqual(code, 200)
        self.assertEqual(row["status"], "incomplete")
        self.assertTrue(row["error"])
        self.assertIn("message_log", row)
        self.assertIsNone(row["message_log"])
        self.assertFalse(self.request("GET", "/health")[1]["busy"])
