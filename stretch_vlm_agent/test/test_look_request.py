"""Exercise absolute head targets through HTTP and the skill executor."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from api.robot import SkillAPI
from robot.executor import RobotSkillExecutor, parse_skill_step


class LookRequestTests(unittest.TestCase):
    def setUp(self):
        self.api = SkillAPI(port=0)
        self.api.start()
        self.addCleanup(self.api.close)
        self.api.set_state(ready=True)
        self.http = build_opener(ProxyHandler({}))
        self.url = f"http://127.0.0.1:{self.api.port}/actions"

    def submit(self, fields, skill="look"):
        request = Request(self.url, data=json.dumps({"skill": skill, **fields}).encode(),
                          headers={"Content-Type": "application/json"})
        with self.http.open(request, timeout=3) as response:
            self.assertEqual(response.status, 202)
            return json.load(response)["id"]

    def test_optional_axes_reach_adapter_via_executor(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = Mock(robot_id="robot_1", step_count=0, phase=None)
            executor = RobotSkillExecutor(adapter, Path(directory) / "events.jsonl")
            for fields in [{"pan_deg": 0}, {"tilt_deg": -35}, {"pan_deg": -30, "tilt_deg": 12},
                           {"pan_deg": math.degrees(-3.9), "tilt_deg": math.degrees(.79)}]:
                with self.subTest(fields=fields):
                    uid = self.submit(fields)
                    adapter.actions.return_value = iter(())
                    self.assertTrue(self.api.run_one(executor.execute_step))
                    adapter.actions.assert_called_with("look", target=fields, object_id=None)
                    with self.http.open(self.url + "/" + uid, timeout=3) as response:
                        row = json.load(response)
                    self.assertEqual(row["status"], "succeeded", row)
                    self.assertEqual(row["request"], {"skill": "look", **fields})

    def test_gripper_view_has_its_own_action_and_accepts_no_arguments(self):
        skill = "look_at_gripper"
        for fields in ({"pan_deg": 0}, {"tilt_deg": -30}, {"target": "can"}):
            with self.subTest(fields=fields):
                with self.assertRaises(HTTPError) as raised:
                    self.submit(fields, skill)
                self.assertEqual(raised.exception.code, 400)
                raised.exception.close()
                with self.assertRaises(ValueError):
                    parse_skill_step({"skill": skill, **fields})
        with tempfile.TemporaryDirectory() as directory:
            adapter = Mock(robot_id="robot_1", step_count=0, phase=None)
            adapter.actions.return_value = iter(())
            executor = RobotSkillExecutor(adapter, Path(directory) / "events.jsonl")
            uid = self.submit({}, skill)
            self.assertTrue(self.api.run_one(executor.execute_step))
            adapter.actions.assert_called_once_with(skill, target=None, object_id=None)
            with self.http.open(self.url + "/" + uid, timeout=3) as response:
                row = json.load(response)
            self.assertEqual(row["status"], "succeeded")
            self.assertEqual(row["request"], {"skill": skill})
            self.assertEqual(row["result"]["skill"], skill)

    def test_invalid_targets_are_rejected_before_queueing(self):
        for fields in [{}, {"pan_deg": True}, {"tilt_deg": None}, {"pan_deg": "5"},
                       {"tilt_deg": float("nan")}, {"pan_deg": float("inf")},
                       {"pan_deg": 10 ** 500}, {"pan_deg": 86}, {"pan_deg": -224},
                       {"tilt_deg": 46}, {"tilt_deg": -88}, {"pan_deg": 5, "bad": 1}]:
            with self.subTest(fields=fields):
                with self.assertRaises(HTTPError) as raised:
                    self.submit(fields)
                self.assertEqual(raised.exception.code, 400)
                raised.exception.close()
                with self.assertRaises(ValueError):
                    parse_skill_step({"skill": "look", **fields})
