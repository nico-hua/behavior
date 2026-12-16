"""Real HTTP to a local model fixture and the production scheduler with simulated agents."""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from central_planner.api import create_app

ROOT = Path(__file__).resolve().parents[1]


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = self.root / ".env"
        self.runs = self.root / "runs"
        env = patch.dict("os.environ", {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.prompts = []
        self.plan = json.loads((ROOT / "examples/demo.json").read_text(encoding="utf-8"))
        self.gate = threading.Event()
        self.gate.set()
        fixture = self

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.prompts.append(json.loads(payload["messages"][1]["content"]))
                fixture.gate.wait(8)
                response = {"choices": [{"finish_reason": "stop",
                                         "message": {"role": "assistant", "content": json.dumps(fixture.plan)}}]}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.gate.set)
        self.env.write_text(f"PLANNER_BASE_URL=http://127.0.0.1:{server.server_port}/v1\n"
                            "PLANNER_MODEL=test-model\nPLANNER_API_KEY=private-key\n", encoding="utf-8")

    def client(self):
        return TestClient(create_app(config=ROOT / "examples/simulated.json", env_file=self.env,
                                     runs=self.runs, poll_interval=.01))

    def wait_for(self, client, location, *statuses):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            response = client.get(location)
            self.assertEqual(response.status_code, 200, response.text)
            row = response.json()
            if row["status"] in statuses:
                return row
            time.sleep(.01)
        self.fail(f"task did not reach {statuses}, last response was {row}")

    def test_accepted_before_model_returns_and_results_survive_restart(self):
        self.gate.clear()
        with self.client() as client:
            request = client.post("/tasks", json={"task": "  搬运两件物品并汇报  "})
            self.assertEqual(request.status_code, 202, request.text)
            uid = request.json()["id"]
            location = request.headers["location"]
            self.assertEqual(location, "/tasks/" + uid)
            self.assertEqual(client.get(location).json()["status"], "planning")
            self.assertEqual(client.get("/health").json()["active_task_id"], uid)
            self.assertEqual(client.post("/tasks", json={"task": "重复任务"}).status_code, 409)
            self.gate.set()
            running = self.wait_for(client, location, "running")
            self.assertEqual(running["instruction"], "搬运两件物品并汇报")
            self.assertEqual(len(running["plan"]["tasks"]), 3)
            final = self.wait_for(client, location, "succeeded")
            self.assertEqual(final["summary"], {"succeeded": 3})
            self.assertEqual({r["robot_id"] for r in final["tasks"].values()}, {"r1", "r2"})
            self.assertTrue(all(r["local_id"] for r in final["tasks"].values()))
            self.assertFalse(client.get("/health").json()["busy"])
            self.assertEqual(self.prompts[0]["instruction"], final["instruction"])
            self.assertEqual(len(self.prompts), 1)
            saved = (self.runs / (uid + ".json")).read_text(encoding="utf-8")
            self.assertEqual(json.loads(saved), final)
            self.assertNotIn("private-key", saved)
        with self.client() as client:
            self.assertEqual(client.get(location).json(), final)
            self.assertEqual(len(self.prompts), 1)

    def test_plan_only_skips_execution_and_next_request_reads_updated_shared_scene(self):
        with self.client() as client:
            def submit(preview):
                reply = client.post("/tasks", json={"instruction": "整理桌面", "plan_only": preview})
                self.assertEqual(reply.status_code, 202, reply.text)
                return self.wait_for(client, reply.headers["location"], "planned" if preview else "succeeded")

            preview = submit(True)
            self.assertTrue(preview["plan"])
            self.assertFalse(preview["tasks"])
            submit(False)
            submit(True)
        positions = [p["scene"]["objects"]["can"]["state"]["on"] for p in self.prompts]
        self.assertEqual(positions, ["left_table", "left_table", "tray"])

    def test_rejects_bad_input_and_unconfigured_llm_without_dispatch(self):
        self.env.write_text("", encoding="utf-8")
        with self.client() as client:
            self.assertFalse(client.get("/health").json()["configured"])
            for bad in [{}, {"task": "  "}, {"task": 12}, {"task": "x", "url": "sim://bad"},
                        {"task": "x", "instruction": "y"}, {"task": "x", "plan_only": "no"}]:
                with self.subTest(body=bad):
                    self.assertEqual(client.post("/tasks", json=bad).status_code, 422)
            self.assertEqual(client.post("/tasks", json={"task": "整理"}).status_code, 503)
            for key in ("garbage", "0" * 32):
                self.assertEqual(client.get("/tasks/" + key).status_code, 404)
            self.assertFalse(self.prompts)

    def test_bad_dag_is_recorded_and_frees_service(self):
        self.plan["tasks"][0]["depends_on"] = ["missing"]
        with self.client() as client:
            reply = client.post("/tasks", json={"task": "整理"})
            self.assertEqual(reply.status_code, 202)
            failed = self.wait_for(client, reply.headers["location"], "failed")
            self.assertTrue(failed["error"])
            self.assertFalse(failed["tasks"])
            self.assertIsNotNone(failed["ended_at"])
            self.assertFalse(client.get("/health").json()["busy"])

    def test_shutdown_marks_unfinished_runs_and_never_replays(self):
        self.gate.clear()
        with self.client() as client:
            reply = client.post("/tasks", json={"task": "整理"})
            location = reply.headers["location"]
        self.gate.set()
        with self.client() as client:
            row = client.get(location).json()
            self.assertEqual(row["status"], "interrupted")
            self.assertIsNotNone(row["ended_at"])
            self.assertLessEqual(len(self.prompts), 1)

    def test_crash_snapshot_never_reports_running_or_invents_finish_time(self):
        uid = "a" * 32
        self.runs.mkdir()
        snapshot = {"id": uid, "instruction": "整理", "status": "running", "started_at": "2026-12-16T12:00:00Z",
                    "tasks": {"a": {"status": "running", "local_id": "one"}, "b": {"status": "pending"}}}
        (self.runs / (uid + ".json")).write_text(json.dumps(snapshot), encoding="utf-8")
        with self.client() as client:
            record = client.get("/tasks/" + uid).json()
            self.assertEqual(record["status"], "interrupted")
            self.assertIsNone(record["ended_at"])
            self.assertEqual(record["summary"], {"unknown": 1, "blocked": 1})
            self.assertEqual(record, client.get("/tasks/" + uid).json())
            self.assertFalse(self.prompts)
