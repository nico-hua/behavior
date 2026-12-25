"""Real FastAPI lifespan, model client, scheduler and filesystem with disposable transports."""
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from behavior_runtime.config import load_scene
from behavior_runtime.api import create_app
from behavior_runtime.store import Store
from central_planner.fleet import Planner
from robot_agent.config import AgentConfig


class Robot:
    def __init__(self, fixture):
        self.fixture = fixture

    def run(self, task, cancel, archive, emit):
        f = self.fixture
        f.tasks.append(task)
        emit({"event": "tool_result", "action_id": "abc", "status": "succeeded"})
        if f.wait:
            cancel.wait(4)
        ok = not cancel.is_set()
        return dict(task_id=task["task_id"], success=ok, summary="done",
                    failure_reason="" if ok else "cancelled", status="succeeded" if ok else "cancelled")


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scene = load_scene()
        self.tasks = []
        self.wait = False
        self.nodes = [{"id": "first", "robot_id": "robot_1", "description": "observe"}]
        self.snapshot = dict(ready=True, session="test", digest=self.scene.digest, scene_id=self.scene.id,
                             stream={"signal_port": 49100}, robots={"robot_1": {"busy": False}},
                             objects=[{"id": "can", "on": ["brown_table"]}])

        def plan(request):
            prompt = json.loads(request.content)["messages"][1]["content"]
            self.context = json.loads(prompt)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": json.dumps({"tasks": self.nodes}), "reasoning_content": "secret-thought"}}]})
        self.planner = Planner("http://planner", "example", "private-key", transport=httpx.MockTransport(plan))

    def client(self):
        def serve(request):
            if request.method == "PUT" and request.url.path == "/viewer/camera":
                return httpx.Response(202, json={"status": "queued", **json.loads(request.content)})
            return httpx.Response(200, json=self.snapshot)
        transport = httpx.MockTransport(serve)
        return TestClient(create_app(self.scene, self.root, planner=self.planner,
                          config=AgentConfig("http://model", "example", "private-key"),
                          sim_transport=transport, workers={"robot_1": Robot(self)}))

    def submit(self, client, **body):
        reply = client.post("/tasks", json={"task": "inspect", **body})
        self.assertEqual(reply.status_code, 202, reply.text)
        return reply.headers["Location"]

    def finish(self, client, url):
        for _ in range(180):
            result = client.get(url).json()
            if result["status"] not in ("planning", "running", "cancelling"):
                return result
            time.sleep(.02)
        self.fail("task not finished")

    def test_viewport_control(self):
        with self.client() as client:
            view = {"camera_eye": [0, 0, 2], "camera_target": [0, 0, 0], "focal_length_mm": 9.1}
            result = client.put("/viewer/camera", json=view)
            self.assertEqual(result.status_code, 202)
            self.assertEqual(result.json(), {"status": "queued", **view})
            self.assertEqual(client.put("/viewer/camera", json={"camera_eye": [0, 1, 2]}).status_code, 422)
            self.assertEqual(client.put("/viewer/camera", json={**view,"focal_length_mm": -1}).status_code, 422)
            self.snapshot["digest"] = "changed"
            self.assertEqual(client.put("/viewer/camera", json=view).status_code, 503)

    def test_live_plan_execution_and_reopen(self):
        with self.client() as client:
            self.assertTrue(client.get("/health").json()["ready"])
            self.assertEqual(client.get("/stream").json()["signal_port"], 49100)
            self.assertEqual(client.post("/tasks", json={"task":"  "}).status_code, 422)
            url = self.submit(client)
            result = self.finish(client, url)
            self.assertEqual(result["status"], "succeeded", result)
            self.assertEqual(len(self.tasks), 1)
            self.assertEqual(result["tasks"]["first"]["task_id"], self.tasks[0]["task_id"])
            self.assertIn("brown_table", str(self.context["scene"]["objects"][1]["on"]))
            self.assertTrue(client.get(url + "/events").json()["events"])
            self.assertEqual(client.get("/tasks").json()["runs"][0]["id"], result["id"])
        with self.client() as client:
            self.assertEqual(client.get(url).json(), result)
        folder = self.root / "runs" / result["id"]
        self.assertEqual(result["models"], {"planner": "example", "agent": "example"})
        self.assertTrue((self.root / "sessions" / "test" / "tasks" / self.tasks[0]["task_id"]).is_dir())
        self.assertTrue((folder / "tasks" / self.tasks[0]["task_id"] / "result.json").is_file())
        self.assertTrue((folder / "planning/dag.json").is_file())
        self.assertNotIn("secret-thought", (folder / "planning/model_response.json").read_text())
        with closing(sqlite3.connect(self.root / "behavior.sqlite3")) as db:
            self.assertEqual(db.execute("select count(*) from actions").fetchone()[0], 1)

    def test_no_dispatch_when_incompatible_or_planning_only(self):
        with self.client() as client:
            url = self.submit(client, plan_only=True)
            self.assertEqual(self.finish(client, url)["status"], "planned")
            self.nodes[0]["robot_id"] = "unknown"
            result = self.finish(client, self.submit(client))
            self.assertEqual(result["status"], "failed")
            self.assertTrue((self.root / "runs" / result["id"] / "planning/model_response.json").is_file())
            self.snapshot["digest"] = "different"
            self.assertFalse(client.get("/health").json()["ready"])
            self.assertEqual(client.post("/tasks",json={"task": "move"}).status_code, 503)
            self.assertFalse(self.tasks)

    def test_cancellation_blocks_new_dispatch(self):
        self.wait = True
        with self.client() as client:
            url = self.submit(client)
            for _ in range(100):
                if self.tasks:
                    break
                time.sleep(.01)
            self.assertTrue(self.tasks)
            self.assertFalse(client.get("/health").json()["ready"])
            self.assertEqual(client.post("/tasks", json={"task": "move"}).status_code, 409)
            self.assertEqual(client.post("/reset").status_code, 409)
            self.assertEqual(client.post(url + "/cancel").status_code, 202)
            self.assertEqual(self.finish(client, url)["status"], "cancelled")
            self.assertEqual(client.post(url + "/cancel").status_code, 409)

    def test_crash_recovery_never_replays(self):
        store = Store(self.root)
        run = store.create("test", False)
        run.update(status="running", session="test", tasks={"x":{"task_id":"a"*32,
                   "robot_id":"robot_1","status":"running"}})
        store.save(run)
        store.close()
        with self.client() as client:
            old = client.get("/tasks/" + run["id"]).json()
            self.assertEqual(old["status"], "interrupted")
            self.assertEqual(old["tasks"]["x"]["status"], "unknown")
            self.assertFalse(client.get("/health").json()["ready"])
            self.assertFalse(self.tasks)
