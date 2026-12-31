"""Real FastAPI lifespan, model client, scheduler and filesystem with disposable transports."""
import asyncio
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
from central_planner.planner import Planner
from robot_agent.config import AgentConfig


class Robot:
    def __init__(self, fixture):
        self.fixture = fixture

    def run(self, task, cancel, archive, emit):
        f = self.fixture
        f.tasks.append(task)
        f.started.set()
        emit({"event": "tool_result", "action_id": "abc", "status": "succeeded"})
        if f.wait:
            cancel.wait(15)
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
        self.started = threading.Event()
        self.wait = False
        self.nodes = [{"id": "first", "robot_id": "robot_1", "description": "observe"}]
        self.snapshot = dict(ready=True, session="test", digest=self.scene.digest, scene_id=self.scene.id,
                             stream={"signal_port": 49100}, robots={"robot_1": {"busy": False}},
                             objects=[{"id": "can", "on": ["brown_table"]}])

        def plan(request):
            prompt = json.loads(request.content)["messages"][1]["content"]
            self.context = json.loads(prompt)
            return httpx.Response(200, json={"usage": {"prompt_tokens": 32, "completion_tokens": 13,
                "prompt_cache_hit_tokens": 8, "completion_tokens_details": {"reasoning_tokens": 4}},
                "choices": [{"finish_reason": "stop",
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
            metrics = [e for e in client.get(url + "/events").json()["events"] if e["event"] == "model_result"]
            self.assertEqual(len(metrics), 1)
            info = metrics[0]
            self.assertEqual((info["component"], info["model"], info["status"]), ("planner", "example", "succeeded"))
            self.assertEqual((info["prompt_tokens"], info["completion_tokens"], info["reasoning_tokens"],
                              info["cache_hit_tokens"]), (32, 13, 4, 8))
            self.assertGreaterEqual(info["duration_ms"], 0)
            self.assertNotIn("secret-thought", str(info))
            self.assertEqual(info.get("total_tokens"), 45)
            self.assertEqual(result["model_usage"]["planner"]["total_tokens"], 45)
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
            planned = self.finish(client, url)
            self.assertEqual(planned["status"], "planned")
            self.assertIn("model_usage", planned)
            usage = planned["model_usage"]
            self.assertEqual(usage["agent"]["calls"], 0)
            self.assertEqual(usage["agent"]["total_tokens"], 0)
            self.assertEqual(usage["total"], usage["planner"])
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
            # Synchronize on dispatch, independent of model setup and archive fsync latency.
            if not self.started.wait(12):
                self.fail(f"Worker not dispatched: {client.get(url).json()}")
            self.assertTrue(self.tasks)
            self.assertFalse(client.get("/health").json()["ready"])
            self.assertEqual(client.post("/tasks", json={"task": "move"}).status_code, 409)
            self.assertEqual(client.post("/reset").status_code, 409)
            self.assertEqual(client.post(url + "/cancel").status_code, 202)
            self.assertEqual(self.finish(client, url)["status"], "cancelled")
            self.assertEqual(client.post(url + "/cancel").status_code, 409)

    def test_cancel_during_planning_counts_request_without_inventing_tokens(self):
        started = threading.Event()

        async def pending(request):
            started.set()
            await asyncio.sleep(10)
            raise AssertionError("cancel should interrupt the request")

        self.planner.transport = httpx.MockTransport(pending)
        with self.client() as client:
            url = self.submit(client)
            self.assertTrue(started.wait(3))
            self.assertEqual(client.post(url + "/cancel").status_code, 202)
            result = self.finish(client, url)
            self.assertEqual(result["status"], "cancelled")
            self.assertIn("model_usage", result)
            usage = result["model_usage"]["planner"]
            self.assertEqual((usage["calls"], usage["missing_usage_calls"]), (1, 1))
            self.assertIsNone(usage["total_tokens"])

    def test_invalid_draft_is_kept_and_revision_not_dispatched_for_plan_only(self):
        requests = []
        def reply(request):
            context = json.loads(json.loads(request.content)["messages"][1]["content"])
            requests.append(context)
            tasks = self.nodes if len(requests) == 2 else [dict(self.nodes[0], depends_on=["first"])]
            return httpx.Response(200, json={"choices":[{"finish_reason":"stop",
                "message":{"content":json.dumps({"tasks":tasks})}}]})
        self.planner.transport = httpx.MockTransport(reply)
        with self.client() as client:
            result = self.finish(client, self.submit(client, max_replans=1, pair_id="pair-1", plan_only=True))
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["model_usage"]["planner"]["calls"], 2)
        self.assertNotIn("current_run", requests[0])
        self.assertNotIn("pair-1", str(requests))
        self.assertIn("current_run", requests[1])
        self.assertIsNone(result["timing"]["execution_ms"])
        self.assertEqual([p["valid"] for p in result["plans"]], [False, True])
        folder = self.root / "runs" / result["id"]
        self.assertTrue((folder / "planning/attempt_000/draft.json").exists())
        self.assertTrue((folder / "planning/G0.json").exists())
        self.assertEqual(self.tasks, [])

    def test_safe_failure_replans_once_with_fresh_assignment(self):
        from unittest.mock import patch
        def dispatch(_, task, cancel, archive, emit):
            self.tasks.append(task)
            ok = len(self.tasks) == 2
            return dict(task_id=task["task_id"], status="succeeded" if ok else "failed",
                        success=ok, evidence_refs=["observation:1"], summary="ok" if ok else "", failure_reason=None if ok else "无法定位")
        with patch.object(Robot, "run", dispatch), self.client() as client:
            result = self.finish(client, self.submit(client, max_replans=1))
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["plan_version"], 1)
        self.assertEqual(len(result["previous_tasks"]), 1)
        self.assertEqual(len({t["task_id"] for t in self.tasks}), 2)
        self.assertEqual(len(result["recoveries"]), 1)
        self.assertIn("无法定位", str(self.context["current_run"]))
        folder = self.root / "runs" / result["id"]
        self.assertTrue((folder / "final_snapshot.json").exists())
        t = result["timing"]
        self.assertAlmostEqual(t["planning_ms"] + t["execution_ms"], t["total_ms"])

    def test_dispatch_has_description_with_ids_but_no_scene_context(self):
        self.nodes[0]["description"] = "观察易拉罐（can）"
        self.nodes.append(dict(id="second", robot_id="robot_1", description="汇报易拉罐（can）的情况",
                               depends_on=["first"]))
        with self.client() as client:
            result = self.finish(client, self.submit(client))
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(len(self.tasks), 2)
        self.assertFalse(result["plans"][0].get("warnings"))
        for task, node in zip(self.tasks, self.nodes):
            self.assertEqual(task["description"], node["description"])
            self.assertNotIn("context", result["tasks"][task["node_id"]])
            self.assertFalse({"context","goal","placement","required_skills","objects","resources"} & task.keys())
            path = self.root / "runs" / result["id"] / "tasks" / task["task_id"] / "task.json"
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["description"], node["description"])
            self.assertNotIn("context", saved)
        self.assertEqual(self.tasks[1]["dependency_results"]["first"]["summary"], "done")
        self.assertEqual(set(result["plan"]), {"tasks"})

    def test_object_reference_warnings_preserve_draft_and_dispatch_without_replanning(self):
        descriptions = (
            ("观察易拉罐（can），确认易拉罐稳定放置。", "易拉罐"),
            ("观察易拉罐（not_in_scene）", "not_in_scene"),
            ("观察易拉罐（brown_table）", "brown_table"),
            ("观察 can", "can"),
        )
        with self.client() as client:
            for text, reference in descriptions:
                with self.subTest(text=text):
                    self.nodes[0]["description"] = text
                    result = self.finish(client, self.submit(client, max_replans=1))
                    self.assertEqual(result["status"], "succeeded", result)
                    self.assertIsNone(result["error"])
                    self.assertEqual(result["recoveries"], [])
                    proposal, = result["plans"]
                    self.assertTrue(proposal["valid"])
                    self.assertIn(reference, str(proposal["warnings"]))
                    self.assertEqual(self.tasks[-1]["description"], text)
                    self.assertNotIn("warnings", self.tasks[-1])
                    folder = self.root / "runs" / result["id"] / "planning"
                    self.assertEqual(json.loads((folder / "draft.json").read_text())["tasks"], self.nodes)
                    validation = json.loads((folder / "attempt_000/validation.json").read_text())
                    self.assertTrue(validation["ok"])
                    self.assertEqual(validation["warnings"], proposal["warnings"])
        self.assertEqual(len(self.tasks), len(descriptions))

    def test_crash_recovery_never_replays(self):
        store = Store(self.root)
        run = store.create("test", False)
        run.update(status="running", session="test", tasks={"x":{"task_id":"a"*32,
                   "robot_id":"robot_1","status":"running"}})
        store.save(run)
        store.emit(run["id"], {"event": "model_result", "status": "succeeded", "component": "agent",
                               "duration_ms": 120, "total_tokens": 22}, "a"*32, "robot_1")
        store.close()
        with self.client() as client:
            old = client.get("/tasks/" + run["id"]).json()
            self.assertEqual(old["status"], "interrupted")
            self.assertEqual(old["tasks"]["x"]["status"], "unknown")
            self.assertIn("model_usage", old)
            self.assertEqual(old["model_usage"]["agent"]["total_tokens"], 22)
            self.assertFalse(client.get("/health").json()["ready"])
            self.assertFalse(self.tasks)

    def test_multiple_model_steps_roll_up_by_assignment_and_robot(self):
        with closing(Store(self.root)) as store:
            run = store.create("observe", False)
            uid = run["id"]
            run["status"] = "running"
            for name, rid in (("first", "left"), ("second", "right"), ("last", "left")):
                run["tasks"][name] = {"task_id": name, "robot_id": rid, "status": "running"}
            store.save(run)

            def record(task_id, robot, ms, **counts):
                store.emit(uid, {"event": "model_result", "component": "agent" if robot else "planner",
                                 "duration_ms": ms, "status": "succeeded", **counts}, task_id, robot)

            record(None, None, 90, total_tokens=105)
            record("first", "left", 40, total_tokens=60, prompt_tokens=55, completion_tokens=5,
                   cache_hit_tokens=20, reasoning_tokens=1)
            record("second", "right", 20, total_tokens=10)
            store.emit(uid, {"event": "tool_call", "step": 1}, "first", "left")
            record("first", "left", 25, total_tokens=12)
            record("last", "left", 9, status="failed")
            live = store.get(uid)
            self.assertIn("model_usage", live)
            self.assertEqual(live["model_usage"]["agent"]["calls"], 4)
            run["status"] = "failed"
            for key, row in run["tasks"].items():
                row["status"] = "failed" if key == "last" else "succeeded"
            store.save(run)
            result = store.get(uid)
            folder = store.directory(uid)
            self.assertEqual(json.loads((folder / "result.json").read_text()), result)
            self.assertEqual(result["model_usage"], live["model_usage"])
            totals = result["model_usage"]
            self.assertEqual((totals["total"]["calls"], totals["total"]["total_tokens"]), (5, 187))
            self.assertEqual((totals["agent"]["total_tokens"], totals["agent"]["duration_ms"]), (82, 94))
            self.assertEqual((totals["agent"]["missing_usage_calls"], totals["agent"]["failed_calls"]), (1, 1))
            self.assertEqual(totals["robots"]["right"]["calls"], 1)
            self.assertEqual(totals["robots"]["left"]["calls"], 3)
            self.assertEqual(totals["robots"]["left"]["total_tokens"], 72)
            self.assertIsNone(result["tasks"]["last"]["model_usage"]["total_tokens"])
            first = json.loads((folder / "tasks/first/result.json").read_text())["model_usage"]
            self.assertEqual(first, result["tasks"]["first"]["model_usage"])
            self.assertEqual((first["calls"], first["total_tokens"], first["duration_ms"]), (2, 72, 65))
