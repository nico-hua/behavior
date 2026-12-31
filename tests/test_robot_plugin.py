"""A third robot type should only need a plugin, prompt, profile and adapter."""
from email.message import Message
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import yaml

import robot_agents
from behavior_runtime import ROOT
from behavior_runtime.config import DEFAULT_SCENE, Profile, load_scene, read_yaml
from behavior_runtime.runtime import make_workers
from behavior_runtime.sim.fleet import FleetAPI, create_fleet_app
from behavior_runtime.sim.world import JointSimulation
from robot_agent.config import AgentConfig
from robot_agent.plugin import RobotPlugin, ToolSpec, load_plugin
from robot_agent.robot_client import RobotClient
from robot_agent.skills import function_tools, validate_action
from tests.agent_fixtures import call, reply, report, task


class Scanner:
    step_count = 0
    phase = current_skill = current_skill_id = None

    def __init__(self, env, robot, scene):
        self.robot_id = robot.name

    def command(self):
        return 0

    def base_pose(self):
        return (0, 0, 0), 0

    def execute_skill(self, skill, arguments):
        self.received = (skill, arguments)
        yield arguments["degrees"]
        return {"tilted": True, "private_debug": "internal"}

    def after_step(self):
        self.step_count += 1
        return {"phase": "tilting"}


class RobotPluginTests(unittest.TestCase):
    def test_controller_does_not_load_physics_or_legacy_standalone_packages(self):
        code = """
import sys
from behavior_runtime.config import load_scene
from behavior_runtime.runtime import make_workers
scene = load_scene("configs/scenes/high_shelf_transfer.yaml")
workers = make_workers(scene, None, "http://sim")
assert len(workers) == 2
assert not {"omnigibson", "agent", "api", "robot",
            "robot_agents.franka_vlm_agent.robot.adapter", "robot_agents.stretch_vlm_agent.robot.adapter"} & sys.modules.keys()
"""
        subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, check=True)

    def test_unknown_controllers_and_import_paths_are_rejected(self):
        for name in ("not_a_real_controller", "../robot", "robot.adapter", "sys:exit"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_plugin(name)

    def test_bad_camera_declarations_are_rejected_at_startup(self):
        profile = load_scene().profiles["stretch"]
        for cameras in ({"lens": {}}, {"lens": {"link": " "}}, {"errors": {"link": "top"}},
                        {"session": {"link": "top"}}, {"event": {"link": "top"}}):
            with self.subTest(cameras=cameras), self.assertRaises(ValueError):
                Profile.model_validate({**profile, "cameras": cameras})

    def test_reserved_names_and_shared_signatures_fail_before_dispatch(self):
        for name in ("pick", "navigate", "place_on", "observe", "get_robot_pose", "report_task_result"):
            plugin = RobotPlugin(Path(__file__), {name: ToolSpec({"item": "graspable"})}, Scanner)
            with self.subTest(name=name), patch("robot_agent.plugin.import_module",
                                               return_value=SimpleNamespace(PLUGIN=plugin)):
                with self.assertRaisesRegex(ValueError, name):
                    load_plugin("invalid_scanner")

    def test_tool_is_disabled_when_optional_targets_cannot_meet_minimum(self):
        spec = {"description": "Inspect a surface", "min_parameters": 1, "parameters": {
            "surface": {"type": "object_ref", "role": "surface", "required": False, "description": "Surface"}}}
        scene = SimpleNamespace(profiles={"scanner": {"skills": {"inspect": spec}}}, by_role=lambda role: [])
        self.assertEqual(function_tools(scene, "scanner"), [])
        with self.assertRaises(ValueError):
            validate_action(scene, "scanner", "inspect", {"surface": "missing"})

    def test_new_tool_round_trip_without_editing_registry(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        package = root / "robot_agents" / "scanner_vlm_agent"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "instructions.md").write_text("Scanner operator", encoding="utf-8")
        (package / "plugin.py").write_text("""
from pathlib import Path
from robot_agent.plugin import RobotPlugin, ToolSpec
from tests.test_robot_plugin import Scanner
PLUGIN = RobotPlugin(
    prompt=Path(__file__).with_name("instructions.md"), create_adapter=Scanner,
    tools={"tilt": ToolSpec({"degrees": "number"})}, feedback_fields=("tilted",),
)
""", encoding="utf-8")
        profile = root / "scanner"
        profile.mkdir()
        (profile / "robot.yaml").write_text("""
type: scanner
description: test scanner
implementation: {controller: scanner}
simulation: {model: scanner}
cameras: {overhead: {link: top}}
limitations: []
""", encoding="utf-8")
        (profile / "skills.yaml").write_text("""
skills:
  tilt:
    description: Tilt the scanner
    parameters:
      degrees: {type: number, minimum: -10, maximum: 10, required: true, description: Tilt angle}
""", encoding="utf-8")
        layout = read_yaml(DEFAULT_SCENE)
        layout["robots"] = [{"id": "unit", "type": "scanner", "position": [0., 0., 0.]}]
        path = root / "scene.yaml"
        path.write_text(yaml.safe_dump(layout), encoding="utf-8")
        self.addCleanup(load_plugin.cache_clear)
        self.addCleanup(sys.modules.pop, "robot_agents.scanner_vlm_agent.plugin", None)
        self.addCleanup(sys.modules.pop, "robot_agents.scanner_vlm_agent", None)
        with patch.object(robot_agents, "__path__", [str(package.parent), *robot_agents.__path__]):
            scene = load_scene(path, types=root)
        config = AgentConfig("http://vlm", "test", "test", max_steps=2)
        worker = make_workers(scene, config, "http://sim")["unit"]
        self.assertIn("Scanner operator", worker.system)
        self.assertEqual(worker.cameras, ("overhead",))
        self.assertEqual([t["function"]["name"] for t in worker.tools], ["tilt"])

        api = FleetAPI(scene, "demo", port=0)
        self.addCleanup(api.close)
        http = TestClient(create_fleet_app(api), base_url="http://127.0.0.1")
        self.addCleanup(http.close)
        env = SimpleNamespace(step=lambda commands: None)
        adapter = load_plugin("scanner").create_adapter(env, SimpleNamespace(name="unit"), scene)
        world = JointSimulation(env, {"unit": adapter}, api, root, lambda: [])

        def publish():
            api.publish(world.steps, [], {"unit": {}}, {"unit": {"overhead": b"\xff\xd8img\xff\xd9"}},
                        {}, captured_at=f"2099-01-01T00:00:0{world.steps}+00:00")

        def request(path, *, deadline, body=None):
            url = "/robots/unit" + path
            if body is not None:
                response = http.post(url, json=body)
                self.assertEqual(response.status_code, 202, response.text)
                world.tick()
                world.tick()
                publish()
            else:
                response = http.get(url)
            headers = Message()
            for key, value in response.headers.items():
                headers[key] = value
            return response.status_code, headers, response.content

        publish()
        self.assertEqual(http.post("/robots/unit/actions", json={"skill": "tilt", "degrees": 11}).status_code, 400)
        events = []
        with patch.object(RobotClient, "_request", side_effect=request), patch(
            "robot_agent.loop.post_chat", side_effect=[reply(call("tilt", degrees=6)), reply(report())]
        ) as chat:
            result = worker.run(task("unit"), threading.Event(), None, events.append)
        self.assertTrue(result["success"], result)
        self.assertEqual(adapter.received, ("tilt", {"degrees": 6}))
        messages = chat.call_args.args[1]["messages"]
        feedback = next(json.loads(m["content"])["feedback"] for m in messages if m["role"] == "tool")
        self.assertEqual(feedback, {"tilted": True})
        self.assertEqual(sum(e["event"] == "task_report" for e in events), 1)
