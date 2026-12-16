"""Run the same CLI entry point used in the README, including real loopback HTTP."""
from contextlib import redirect_stdout, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest

from central_planner.__main__ import main
from .test_stretch import ROOT, TASK, item, move


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def call(self, *args, exit_code=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(list(args)), exit_code, err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_demo_archives_overlapping_runs_with_unique_task_ids(self):
        result = self.call("demo", "--runs", str(self.root), "--poll", ".01")
        self.assertEqual(result["status"], "succeeded")
        saved = (self.root / (result["id"] + ".json")).read_text(encoding="utf-8")
        self.assertEqual(json.loads(saved), result)
        rows = list(result["tasks"].values())
        self.assertEqual(len({r["local_id"] for r in rows}), len(rows))
        self.assertTrue(any(a["robot_id"] != b["robot_id"] and a["started_at"] < b["ended_at"]
                            and b["started_at"] < a["ended_at"] for a in rows for b in rows))

    def test_live_protocol_plan_only_never_submits_and_run_revalidates_saved_plan(self):
        paths = []
        output = self.root / "plan.json"
        config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        plan = {"tasks": [move()]}
        replies = {
            "/status": {"ready": True, "busy": False, "state": {"session": "room"}},
            "/agent/health": {"ok": True, "configured": True, "busy": False},
            "/robot/pose": {"session": "room", "position_m": [0, 0, 0], "yaw_rad": .5},
            "/scene/objects": {"session": "room", "objects": [
                item("can", "can_of_soda", [0, 0, 0], [.1, .1, .1]),
                item("trash_bin", "trash_can", [1, 1, 0], [2, 2, 1])]},
            "/v1/chat/completions": {"choices": [{"finish_reason": "stop",
                                                  "message": {"content": json.dumps(plan)}}]},
            "/tasks": {"id": TASK, "status": "queued"},
            "/tasks/" + TASK: {"id": TASK, "status": "succeeded", "answer": "没找到", "steps": []},
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                paths.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(202 if self.path == "/tasks" else 200)
                self.end_headers()
                self.wfile.write(json.dumps(replies[self.path]).encode())

            do_POST = do_GET

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:" + str(server.server_port)
        config["robots"][0]["url"] = url
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps(config), encoding="utf-8")
        from unittest.mock import patch
        with patch.dict("os.environ", PLANNER_BASE_URL=url + "/v1", PLANNER_MODEL="local", PLANNER_API_KEY=""):
            data = self.call("plan", "收拾易拉罐", "--config", str(cfg), "--output", str(output))
        self.assertEqual(data, plan)
        self.assertNotIn("/tasks", paths)
        args = ["run", "--plan-file", str(output), "--config", str(cfg), "--runs", str(self.root)]
        result = self.call(*args, exit_code=1)
        self.assertEqual(result["tasks"]["a"]["status"], "unverified")
        self.assertEqual(paths.count("/v1/chat/completions"), 1)
        replies["/scene/objects"]["objects"].pop()
        self.call(*args, exit_code=2)
        self.assertEqual(paths.count("/tasks"), 1)
