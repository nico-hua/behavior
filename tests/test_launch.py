import asyncio
import contextlib
import io
import json
import os
import signal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from behavior_runtime import ROOT
from behavior_runtime.__main__ import DEFAULT_ENV_FILE, load_models, main, parse, sim_environment
from robot_agent.config import AgentConfig


class LaunchOptionsTests(unittest.TestCase):
    def setUp(self):
        self.env_file = Path(self.enterContext(tempfile.TemporaryDirectory())) / ".env"
        self.enterContext(patch("behavior_runtime.__main__.DEFAULT_ENV_FILE", self.env_file))
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_defaults_and_ports(self):
        self.assertEqual(DEFAULT_ENV_FILE, ROOT / ".env")
        for contents in (None, "BEHAVIOR_HOST=\nBEHAVIOR_PORT=\nBEHAVIOR_WEBRTC_IP=\nBEHAVIOR_GPU=\n"):
            with self.subTest(contents=contents):
                if contents is not None:
                    self.env_file.write_text(contents, encoding="utf-8")
                args = parse(["serve"])
                self.assertEqual(args.env_file, self.env_file)
                self.assertEqual((args.host, args.port, args.sim_port), ("127.0.0.1", 18080, 18765))
                self.assertEqual((args.webrtc_ip, args.gpu), (None, 1))
                self.assertFalse(args.planner_use_vlm)
        os.environ["OMNIGIBSON_GPU_ID"] = "2"
        self.assertEqual(parse(["serve"]).gpu, 2)

    def test_launch_precedence_and_simulator_environment(self):
        self.env_file.write_text(
            "BEHAVIOR_HOST=0.0.0.0\nBEHAVIOR_PORT=18081\nBEHAVIOR_WEBRTC_IP=10.1.2.4\nBEHAVIOR_GPU=2\n",
            encoding="utf-8")
        os.environ.update(OMNIGIBSON_GPU_ID="3", PLANNER_API_KEY="private", VLM_API_KEY="secret")
        args = parse(["serve", "--scene", "configs/scenes/rs_int_dual.yaml"])
        self.assertEqual((args.host, args.port, args.webrtc_ip, args.gpu),
                         ("0.0.0.0", 18081, "10.1.2.4", 2))
        env = sim_environment(args, ROOT)
        self.assertNotIn("PLANNER_API_KEY", env)
        self.assertNotIn("VLM_API_KEY", env)
        self.assertEqual(env["STRETCH_WEBRTC_IP"], "10.1.2.4")
        self.assertEqual(env["OMNIGIBSON_GPU_ID"], "2")
        self.assertEqual(env["OMNIGIBSON_HEADLESS"], "1")

        os.environ.update(BEHAVIOR_HOST="10.1.3.2", BEHAVIOR_PORT="18082",
                          BEHAVIOR_WEBRTC_IP="10.1.3.3", BEHAVIOR_GPU="4")
        args = parse(["serve"])
        self.assertEqual((args.host, args.port, args.webrtc_ip, args.gpu),
                         ("10.1.3.2", 18082, "10.1.3.3", 4))
        args = parse(["serve", "--host", "10.1.4.2", "--port", "18083",
                      "--webrtc-ip", "10.1.4.3", "--gpu", "0"])
        self.assertEqual((args.host, args.port, args.webrtc_ip, args.gpu),
                         ("10.1.4.2", 18083, "10.1.4.3", 0))

    def test_host_override_does_not_change_file_or_stream(self):
        self.env_file.write_text("BEHAVIOR_HOST=0.0.0.0\nBEHAVIOR_WEBRTC_IP=10.1.2.3\n", encoding="utf-8")
        args = parse(["serve", "--host", "127.0.0.1"])
        self.assertEqual((args.host, args.webrtc_ip), ("127.0.0.1", "10.1.2.3"))
        self.assertEqual(parse(["serve"]).host, "0.0.0.0")

    def test_check_prints_only_public_launch_options_and_honors_overrides(self):
        self.env_file.write_text(
            "BEHAVIOR_HOST=10.1.2.3/24\nBEHAVIOR_PORT=bad\nBEHAVIOR_GPU=bad\n"
            "BEHAVIOR_WEBRTC_IP=bad\nPLANNER_API_KEY=planner-secret\nVLM_API_KEY=vision-secret\n",
            encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            main(["check", "--host", "0.0.0.0", "--port", "18088", "--gpu", "0", "--webrtc-ip", "10.1.2.8"])
        self.assertNotIn("secret", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["launch"], {
            "host": "0.0.0.0", "port": 18088,
            "webrtc_ip": "10.1.2.8", "gpu": 0,
        })

    def test_invalid_settings_rejected_before_launch(self):
        for setting in ("HOST=10.2.3.4/24", "HOST=0.0.0.0:80", "HOST=http://demo", "WEBRTC_IP=0.0.0.0",
                        "WEBRTC_IP=invalid", "PORT=0", "PORT=65536", "PORT=18765", "PORT=text",
                        "GPU=-1", "GPU=text"):
            self.env_file.write_text("BEHAVIOR_" + setting, encoding="utf-8")
            with self.subTest(setting=setting), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse(["serve"])

    def test_check_reports_independent_model_defaults_and_process_overrides(self):
        self.env_file.write_text(
            "VLM_TRUST_ENV=\nVLM_THINKING=\nPLANNER_TRUST_ENV=true\nPLANNER_THINKING=auto\n"
            "PLANNER_REASONING_EFFORT=max\nVLM_API_KEY=private-key\n", encoding="utf-8")
        os.environ.update(PLANNER_THINKING="ENABLED")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            main(["check"])
        self.assertNotIn("private-key", output.getvalue())
        self.assertEqual(json.loads(output.getvalue()).get("model_options"), {
            "planner": {"trust_env": True, "thinking": "enabled", "reasoning_effort": "max"},
            "agent": {"trust_env": False, "thinking": "disabled", "reasoning_effort": "low"},
        })

    def test_invalid_model_options_name_the_setting_without_exposing_values(self):
        for prefix in ("PLANNER", "VLM"):
            for field in ("TRUST_ENV", "THINKING", "REASONING_EFFORT"):
                key = prefix + "_" + field
                self.env_file.write_text(key + "=mistyped-secret\n", encoding="utf-8")
                with self.subTest(key=key):
                    with self.assertRaisesRegex(ValueError, key) as error:
                        load_models(self.env_file)
                    self.assertNotIn("mistyped-secret", str(error.exception))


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

    def test_one_file_can_select_distinct_models_and_keys(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            path = Path(tmp) / "alternate.env"
            path.write_text(
                "BEHAVIOR_HOST=localhost\nBEHAVIOR_PORT=19090\nBEHAVIOR_GPU=0\n"
                "PLANNER_BASE_URL=https://plan.test/v1\nPLANNER_MODEL=text\nPLANNER_API_KEY=plan-key\n"
                "PLANNER_TIMEOUT=42\nPLANNER_JSON_MODE=true\n"
                "VLM_BASE_URL=https://robot.test/v2\nVLM_MODEL=vision\nVLM_API_KEY=robot-key\n"
                "AGENT_MAX_STEPS=19\nAGENT_TASK_TIMEOUT=400\n", encoding="utf-8")
            args = parse(["serve", "--env-file", str(path)])
            self.assertEqual((args.env_file, args.host, args.port, args.gpu), (path, "localhost", 19090, 0))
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
