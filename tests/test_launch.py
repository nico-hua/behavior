import os
import asyncio
import signal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from behavior_runtime import ROOT
from behavior_runtime.__main__ import load_models, parse, sim_environment
from robot_agent.config import AgentConfig


class LaunchTests(unittest.TestCase):
    def test_replayed_exit_signal_allows_child_cleanup(self):
        from behavior_runtime.__main__ import serve_http
        class FakeServer:
            should_exit = False

            async def serve(self):
                # Uvicorn 0.29 re-raises SIGTERM after closing its sockets.
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        previous = signal.signal(signal.SIGTERM, lambda *_: self.fail("exit signal escaped"))
        try:
            server = FakeServer()
            asyncio.run(serve_http(server))
            self.assertTrue(server.should_exit)
        finally:
            signal.signal(signal.SIGTERM, previous)

    def test_defaults_and_ports(self):
        args = parse(["serve"])
        self.assertEqual((args.host, args.port, args.sim_port), ("127.0.0.1", 18080, 18765))
        self.assertEqual(args.env_file, ROOT / ".env")
        self.assertFalse(args.planner_use_vlm)
        with patch.dict(os.environ, {"PLANNER_API_KEY": "private", "VLM_API_KEY":"secret"}, clear=True):
            env = sim_environment(parse(["serve", "--webrtc-ip", "10.192.48.203"]), ROOT)
        self.assertNotIn("PLANNER_API_KEY", env)
        self.assertNotIn("VLM_API_KEY", env)
        self.assertEqual(env["STRETCH_WEBRTC_IP"], "10.192.48.203")
        self.assertEqual(env["OMNIGIBSON_HEADLESS"], "1")

    def test_one_file_can_select_distinct_models_and_keys(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / "alternate.env"
            path.write_text(
                "PLANNER_BASE_URL=https://plan.test/v1\nPLANNER_MODEL=text\nPLANNER_API_KEY=plan-key\n"
                "PLANNER_TIMEOUT=42\nPLANNER_JSON_MODE=true\n"
                "VLM_BASE_URL=https://robot.test/v2\nVLM_MODEL=vision\nVLM_API_KEY=robot-key\n"
                "AGENT_MAX_STEPS=19\nAGENT_TASK_TIMEOUT=400\n", encoding="utf-8")
            args = parse(["serve", "--env-file", str(path)])
            agent, planner, secret = load_models(args.env_file)
            self.assertEqual(agent, AgentConfig.load(path))
            self.assertEqual((agent.base_url, agent.model, agent.api_key), ("https://robot.test/v2", "vision", "robot-key"))
            self.assertEqual((agent.max_steps, agent.task_timeout), (19, 400))
            self.assertEqual(planner.url, "https://plan.test/v1/chat/completions")
            self.assertEqual((planner.model, planner.timeout, planner.json_mode), ("text", 42, True))
            self.assertEqual(planner.headers, {"Authorization": "Bearer plan-key"})
            self.assertEqual(secret, "plan-key")
            with patch.dict(os.environ, PLANNER_MODEL="override", VLM_API_KEY="new-key"):
                agent, planner, secret = load_models(path)
                self.assertEqual((planner.model, secret), ("override", "plan-key"))
                self.assertEqual((agent.model, agent.api_key), ("vision", "new-key"))
            agent, shared, secret = load_models(path, planner_use_vlm=True)
            self.assertEqual((shared.model, shared.url), ("vision", "https://robot.test/v2/chat/completions"))
            self.assertEqual(secret, agent.api_key)

    def test_planner_credentials_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / "settings"
            path.write_text("VLM_BASE_URL=https://vlm.test/v1\nVLM_MODEL=a\nVLM_API_KEY=robot\n", encoding="utf8")
            self.assertEqual(load_models(path)[1:], (None, ""))
            with patch.dict(os.environ, PLANNER_BASE_URL="https://plan.test/v1", PLANNER_MODEL="b"):
                self.assertEqual(load_models(path)[1].headers, {})
            path.write_text("PLANNER_BASE_URL=https://plan.test/v1\nPLANNER_MODEL=b\nPLANNER_API_KEY=plan\n",
                            encoding="utf8")
            agent, planner, _ = load_models(path)
            self.assertFalse(agent.configured)
            self.assertEqual(agent.api_key, "")
            self.assertEqual(planner.model, "b")
            with self.assertRaises(ValueError):
                load_models(path, planner_use_vlm=True)
