"""Control console HTTP contracts, without a simulator or network access."""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from behavior_runtime.api import create_app
from behavior_runtime.config import load_scene
from behavior_runtime.store import Store
from robot_agent.config import AgentConfig


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        assets = self.root / "web"
        assets.mkdir()
        (assets / "index.html").write_text("<main>console</main>")
        (assets / "app.js").write_text("const demo = 1")
        self.enterContext(patch("behavior_runtime.web.WEB_ROOT", assets))
        self.records = self.root / "records"
        self.scene = load_scene()
        self.snapshot = dict(ready=True, session="test", digest=self.scene.digest,
                             scene_id=self.scene.id, robots={"robot_1": {"busy": False}})
        self.frame = self.records / "sessions" / "test" / "overview.jpg"
        self.frame.parent.mkdir(parents=True)

    def client(self):
        def simulator(request):
            if request.url.path == "/viewer/camera":
                return httpx.Response(202, json={"status": "queued"})
            return httpx.Response(200, json=self.snapshot)

        app = create_app(self.scene, self.records, planner=None, config=AgentConfig("", "", ""),
                         session="test", workers={"robot_1": object()},
                         sim_transport=httpx.MockTransport(simulator))
        return TestClient(app, base_url="http://192.168.0.10:18080")

    def test_assets_scoped_to_web_directory(self):
        (self.root / ".env").write_text("private")
        self.snapshot["digest"] = "loading"
        with self.client() as client:
            page = client.get("/")
            self.assertEqual(page.text, "<main>console</main>")
            self.assertIn("text/html", page.headers["Content-Type"])
            self.assertEqual(client.get("/static/app.js").text, "const demo = 1")
            self.assertEqual(client.get("/static/%2e%2e/.env").status_code, 404)
            self.assertEqual(client.get("/records/behavior.sqlite3").status_code, 404)
            self.assertEqual(client.get("/docs").status_code, 200)
            self.assertFalse(client.get("/health").json()["ready"])

    def test_scene_includes_initial_view_and_preserves_live_view(self):
        self.snapshot["viewer"] = {"status": "applied"}
        # Exercise omitted fields independently of the camera in the default scene.
        self.scene.stream.clear()
        self.scene.stream["camera_target"] = [.1, .2, .3]
        with self.client() as client:
            scene = client.get("/scene").json()
            self.assertEqual(scene["description"], self.scene.description)
            self.assertEqual(scene["viewer"], self.snapshot["viewer"])
            self.assertEqual(scene["default_viewer"], {"camera_eye": [-.64, .85, 1.62],
                                                        "camera_target": [.1, .2, .3], "focal_length_mm": 12.5})

    def test_current_frame_only_and_no_caching(self):
        with self.client() as client:
            url = "/scene/overview.jpg"
            self.assertEqual(client.get(url).status_code, 404)
            for body in (b"frame", b"next frame"):
                self.frame.write_bytes(body)
                reply = client.get(url)
                self.assertEqual(reply.content, body)
                self.assertEqual(reply.headers["content-type"], "image/jpeg")
                self.assertEqual(reply.headers["cache-control"], "no-store")
            self.snapshot["session"] = "other"
            self.assertEqual(client.get(url).status_code, 503)

    def test_overview_cannot_expose_another_file(self):
        private = self.root / ".env"
        private.write_text("private")
        try:
            self.frame.symlink_to(private)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.client() as client:
            self.assertEqual(client.get("/scene/overview.jpg").status_code, 404)

    def test_history_detail_opt_in_without_models_or_full_plan(self):
        with closing(Store(self.records, ("private",))) as store:
            run = store.create("observe private", True)
            run.update(scene_id=self.scene.id, status="planned", ended_at=run["started_at"],
                       plan={"tasks": []}, models={"planner": "demo"})
            store.save(run)
        with self.client() as client:
            short = client.get("/tasks").json()["runs"][0]
            self.assertEqual(short, {k: run[k] for k in ("id", "status", "started_at")})
            detail = client.get("/tasks?details=true&limit=1").json()["runs"][0]
            self.assertEqual(detail, {**short, "instruction": "observe [redacted]", "plan_only": True,
                                      "ended_at": run["ended_at"], "scene_id": self.scene.id, "summary": {}})

    def test_write_origin_includes_scheme_and_port_but_allows_no_origin(self):
        view = {"camera_eye": [0, 0, 2], "camera_target": [0, 0, 0]}
        with self.client() as client:
            for origin in ("null", "http://other:18080", "http://192.168.0.10", "https://192.168.0.10:18080"):
                self.assertEqual(client.post("/reset", headers={"Origin": origin}).status_code, 403)
                self.assertEqual(client.put("/viewer/camera", headers={"Origin": origin}, json=view).status_code, 403)
            for headers in ({}, {"Origin": "http://192.168.0.10:18080"}):
                self.assertEqual(client.put("/viewer/camera", headers=headers, json=view).status_code, 202)
