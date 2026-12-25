import os
import asyncio
import signal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from behavior_runtime import ROOT
from behavior_runtime.__main__ import parse, planner_settings, sim_environment
from agent.main import AgentConfig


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
        with patch.dict(os.environ, {"PLANNER_API_KEY": "private", "VLM_API_KEY":"secret"}, clear=True):
            env = sim_environment(parse(["serve", "--webrtc-ip", "10.192.48.203"]), ROOT)
        self.assertNotIn("PLANNER_API_KEY", env)
        self.assertNotIn("VLM_API_KEY", env)
        self.assertEqual(env["STRETCH_WEBRTC_IP"], "10.192.48.203")
        self.assertEqual(env["OMNIGIBSON_HEADLESS"], "1")

    def test_planner_credentials_are_explicit(self):
        vlm = AgentConfig("https://vlm.test/v1", "a", "key1")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / "settings"
            self.assertIsNone(planner_settings(path, vlm, False)[0])
            shared, _ = planner_settings(path, vlm, True)
            self.assertEqual(shared.url, "https://vlm.test/v1/chat/completions")
            path.write_text("PLANNER_BASE_URL=https://plan.test/v1\nPLANNER_MODEL=b\n", encoding="utf8")
            dedicated, _ = planner_settings(path, vlm, False)
            self.assertEqual(dedicated.url, "https://plan.test/v1/chat/completions")
            self.assertEqual(dedicated.headers, {})
