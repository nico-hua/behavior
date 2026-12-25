"""Exercise both model clients over loopback, including real HTTP proxy routing."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from behavior_runtime.__main__ import load_models
from robot_agent.loop import _chat


class ModelRequestTests(unittest.TestCase):
    def request_pair(self, settings="", *, shared=False):
        requests = []

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                # A proxy receives an absolute URL, a direct origin only the path.
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                task = {"id": "a", "robot_id": "r1", "description": "observe"}
                message = {"role": "assistant", "content": json.dumps({"tasks": [task]})}
                body = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server, tempfile.TemporaryDirectory() as tmp:
            url = f"http://127.0.0.1:{server.server_port}"
            path = Path(tmp) / ".env"
            path.write_text(
                f"PLANNER_BASE_URL={url}/plan\nPLANNER_MODEL=deepseek-flash\nPLANNER_API_KEY=p\n"
                f"VLM_BASE_URL={url}/agent\nVLM_MODEL=deepseek-flash\nVLM_API_KEY=v\n" + settings,
                encoding="utf-8")
            thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
            thread.start()
            try:
                with patch.dict("os.environ", {"HTTP_PROXY": url, "NO_PROXY": ""}, clear=True):
                    agent, planner, _ = load_models(path, planner_use_vlm=shared)
                    asyncio.run(planner.generate("observe", {"robots": [{"id": "r1"}]}, lambda *_: None))
                    _chat(agent, [{"role": "user", "content": "observe"}], 5, lambda: False, tools=[])
            finally:
                server.shutdown()
                thread.join(2)
        return url, requests

    def test_direct_with_thinking_disabled_by_default(self):
        _, requests = self.request_pair()
        self.assertEqual([path for path, _ in requests], ["/plan/chat/completions", "/agent/chat/completions"])
        for _, payload in requests:
            self.assertEqual(payload.get("thinking"), {"type": "disabled"})
            self.assertNotIn("reasoning_effort", payload)

    def test_proxy_and_explicit_thinking_for_agent_only(self):
        url, ((plan_path, plan), (agent_path, agent)) = self.request_pair(
            "VLM_TRUST_ENV=true\nVLM_THINKING=enabled\nVLM_REASONING_EFFORT=high\nPLANNER_THINKING=auto\n")
        self.assertEqual(plan_path, "/plan/chat/completions")
        self.assertNotIn("thinking", plan)
        self.assertNotIn("reasoning_effort", plan)
        self.assertEqual(agent_path, url + "/agent/chat/completions")
        self.assertEqual(agent.get("thinking"), {"type": "enabled"})
        self.assertEqual(agent.get("reasoning_effort"), "high")

    def test_shared_endpoint_keeps_planner_options_independent(self):
        url, ((plan_path, plan), (agent_path, agent)) = self.request_pair(
            "PLANNER_TRUST_ENV=true\nPLANNER_THINKING=enabled\nPLANNER_REASONING_EFFORT=max\n"
            "VLM_THINKING=auto\n", shared=True)
        self.assertEqual(plan_path, url + "/agent/chat/completions")
        self.assertEqual(plan.get("thinking"), {"type": "enabled"})
        self.assertEqual(plan.get("reasoning_effort"), "max")
        self.assertEqual(agent_path, "/agent/chat/completions")
        self.assertNotIn("thinking", agent)
        self.assertNotIn("reasoning_effort", agent)

    def test_provider_specific_fields_preserve_generic_chat_compatibility(self):
        _, ((_, planner), (_, agent)) = self.request_pair(
            "PLANNER_MODEL=qwen3.8-flash\nVLM_MODEL=custom-vision\n")
        self.assertIs(planner.get("enable_thinking"), False)
        for key in ("thinking", "reasoning_effort"):
            self.assertNotIn(key, planner)
            self.assertNotIn(key, agent)
        self.assertNotIn("enable_thinking", agent)

    def test_shared_endpoint_preserves_independent_json_and_thinking_settings(self):
        _, ((_, plan), (_, agent)) = self.request_pair(
            "VLM_MODEL=qwen3.8-flash\nPLANNER_JSON_MODE=true\nPLANNER_THINKING=enabled\n", shared=True)
        self.assertIs(plan.get("enable_thinking"), True)
        self.assertIs(agent.get("enable_thinking"), False)
        self.assertEqual(plan.get("response_format"), {"type": "json_object"})
        self.assertNotIn("reasoning_effort", plan)
        self.assertNotIn("response_format", agent)
