"""HTTP clients use the robot port for both services; the Agent has a private socket."""
from contextlib import closing
from unittest.mock import patch
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.robot import SkillAPI


@unittest.skipUnless(os.name == "posix", "The production Agent uses a POSIX Unix socket")
class UnifiedHTTPTests(unittest.TestCase):
    def setUp(self):
        from api.agent_socket import create_agent_socket_server
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.path = root / "agent.sock"
        self.release = threading.Event()
        self.called = threading.Event()
        config = SimpleNamespace(runs_dir=root/"tasks", model="mock", configured=True,
                                 api_key="test-key", robot_url="unused")

        def run(config, robot, task, emit):
            self.called.set()
            self.release.wait(8)
            return {"status":"succeeded", "answer":task}

        self.backend = create_agent_socket_server(config, self.path, runner=run, robot_factory=lambda _: None)
        self.thread = threading.Thread(target=self.backend.serve_forever,
                                       kwargs={"poll_interval": .02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_agent)
        self.addCleanup(self.release.set)
        self.api = SkillAPI(port=0, agent_socket=self.path)
        self.api.start()
        self.addCleanup(self.api.close)

    def stop_agent(self):
        if self.backend is not None:
            self.backend.shutdown()
            self.thread.join()
            self.backend.server_close()
            self.backend = None

    def request(self, method, path, body=None, headers=None):
        with closing(http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=3)) as conn:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, json.load(response), response.getheader("Location")

    def test_both_services_and_receipt_use_one_port(self):
        self.assertFalse(self.request("GET","/health")[1]["ready"])
        self.assertEqual(self.request("GET","/agent/health")[1]["model"],"mock")
        headers = {"Content-Type":"application/json"}
        code,task,location = self.request("POST","/tasks",b'{"task":"hello"}',headers)
        self.assertEqual(code,202)
        self.assertEqual(location,"/tasks/"+task["id"])
        self.assertTrue(self.called.wait(2))
        self.assertEqual(self.request("GET",location)[1]["task"],"hello")
        self.assertEqual(self.request("POST","/tasks",b'{"task":"second"}',headers)[0],409)
        self.assertEqual(self.request("GET","/tasks/"+"0"*32)[0],404)
        self.assertEqual(self.request("GET","/tasks/not-an-id")[0],404)

    def test_backend_unavailability_does_not_break_scene(self):
        self.stop_agent()
        self.api.set_state(ready=True)
        self.assertEqual(self.request("GET","/agent/health")[0],503)
        self.assertEqual(self.request("POST","/tasks",b'{"task":"test"}',{"Content-Type":"application/json"})[0],503)
        self.assertTrue(self.request("GET","/health")[1]["ready"])

    def test_cancel_running_task_by_id_on_public_port(self):
        code, task, location = self.request("POST", "/tasks", b'{"task":"look"}',
                                            {"Content-Type": "application/json"})
        self.assertEqual(code, 202)
        self.assertTrue(self.called.wait(2))
        cancel = location + "/cancel"
        self.assertEqual(self.request("POST", "/tasks/" + "0"*32 + "/cancel")[0], 404)
        self.assertEqual(self.request("GET", cancel)[0], 404)
        self.assertEqual(self.request("POST", cancel, headers={"Origin": "https://elsewhere.example"})[0], 403)
        self.assertEqual(self.request("POST", cancel, b'{"id":"other"}',
                                      {"Content-Type": "application/json"})[0], 400)
        code, row, link = self.request("POST", cancel)
        self.assertEqual((code, row["status"], row["id"], link), (202, "cancelling", task["id"], location))
        self.assertEqual(self.request("GET", location)[1]["status"], "cancelling")
        self.release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            row = self.request("GET", location)[1]
            if row["status"] == "cancelled":
                break
            time.sleep(.02)
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(self.request("POST", cancel)[:2], (200, row))

    def test_never_forwards_nonlocal_host_or_invalid_body_framing(self):
        self.assertEqual(self.request("POST","/tasks",b"{}",{"Content-Type":"application/json","Host":"elsewhere"})[0],403)
        self.assertEqual(self.request("POST","/tasks",b"{}",{"Content-Type":"text/plain"})[0],415)
        self.assertEqual(self.request("POST","/tasks",b'{"duplicate":1,"duplicate":2}',{"Content-Type":"application/json"})[0],400)
        with socket.create_connection(("127.0.0.1",self.api.port),timeout=2) as conn:
            conn.sendall(b"POST /tasks HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                         b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}")
            self.assertIn(b" 400 ",conn.recv(100))
        self.assertFalse(self.called.is_set())


class PublicGatewayTests(unittest.TestCase):
    def test_openapi_and_swagger_describe_real_routes(self):
        api = SkillAPI(port=0)
        api.start()
        self.addCleanup(api.close)
        with closing(http.client.HTTPConnection("127.0.0.1", api.port, timeout=3)) as conn:
            conn.request("GET", "/openapi.json")
            response = conn.getresponse()
            self.assertEqual(response.status,200)
            routes=json.load(response)["paths"]
        for path,method in (("/tasks","post"),("/tasks/{task_id}","get"),("/tasks/{task_id}/cancel","post"),
                            ("/agent/health","get"),("/actions/{action_id}/cancel","post"),
                            ("/health","get"),("/status","get"),("/actions","post"),
                            ("/actions/{action_id}","get"),("/reset","post"),("/scene/objects","get"),
                            ("/robot/pose","get"),("/cameras/head","get"),("/cameras/wrist","get")):
            self.assertIn(method,routes[path])
        self.assertIn("requestBody",routes["/tasks"]["post"])
        with closing(http.client.HTTPConnection("127.0.0.1", api.port, timeout=3)) as conn:
            conn.request("GET", "/docs")
            response = conn.getresponse()
            self.assertEqual(response.status,200)
            self.assertIn("text/html",response.getheader("Content-Type"))
            self.assertIn(b"SwaggerUIBundle",response.read())

    def test_health_redirects_only_exact_agent_routes(self):
        api = SkillAPI(port=0, agent_socket=Path("unused.sock"))
        api.start()
        self.addCleanup(api.close)
        with patch("api.app.request_agent", return_value=(200, b'{"ok":true}', None)) as backend:
            with closing(http.client.HTTPConnection("127.0.0.1", api.port, timeout=3)) as conn:
                conn.request("GET", "/agent/health")
                resp = conn.getresponse()
                self.assertEqual(resp.status,200)
                self.assertEqual(json.load(resp),{"ok":True})
            backend.assert_called_once_with(Path("unused.sock"), "GET", "/health", None)
            for path in ("/tasks/http://example.com","/agent/health?extra=1","/tasks/../health"):
                with closing(http.client.HTTPConnection("127.0.0.1", api.port, timeout=3)) as conn:
                    conn.request("GET",path)
                    resp=conn.getresponse()
                    self.assertEqual(resp.status,404)
                    resp.read()
            self.assertEqual(backend.call_count,1)
