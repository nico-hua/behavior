"""CPU regression for the production service loop's reset failure and retry path."""
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from robot import serve
from api.robot import SkillAPI


class ResetRecoveryTests(unittest.TestCase):
    def test_unreadable_pose_does_not_block_reset_retry_or_hide_failure_cause(self):
        api = SkillAPI(port=0)
        adapter = Mock(phase=None, step_count=0, objects={})
        adapter.base_pose.return_value = ([0., 0.], 0.)
        reports = iter([
            {"success": False, "failure_stage": "load_scene_state", "error": "ValueError: bad transform"},
            {"success": False, "failed_checks": ["robot_upright", "can_on_source_table"]},
            {"success": True},
        ])

        def geometry(env, robot_adapter):
            robot_adapter.base_pose()
            return [{"id": "blue_table"}], {"id": "robot_1", "position_m": [0., 0., 0.], "yaw_rad": 0.}

        def restore():
            report = next(reports)
            if report["success"]:
                adapter.base_pose.side_effect = None
            return report

        simulator = Mock()
        simulator.app.is_running.side_effect = [True] * 4 + [False]
        runner = api.run_one
        records = []
        ticks = iter(["reset", "idle", "reset", "reset"])

        def poll(execute, reset):
            if next(ticks) == "idle":
                self.assertFalse(api._status()["ready"])
                return False
            if not records:
                adapter.base_pose.side_effect = ValueError("physics pose unavailable")
            row = api._submit({}, operation="reset")
            runner(execute, reset)
            records.append(api._get_action(row["id"]))
            return True

        with tempfile.TemporaryDirectory() as session, ExitStack() as stack:
            modules = {
                "numpy": Mock(), "torch": Mock(), "omnigibson": simulator,
                "omnigibson.macros": Mock(), "omnigibson.object_states": Mock(),
                "robot.adapter": SimpleNamespace(StretchAdapter=lambda env: adapter, WorkstationEnvironment=Mock()),
                "robot.scene_observation": SimpleNamespace(read_geometry=geometry),
                "robot.camera_observation": SimpleNamespace(RobotCameras=Mock(return_value=Mock(
                    capture=Mock(return_value={"head": b"head", "wrist": b"wrist"})))),
                "robot.reset_scene": SimpleNamespace(SceneReset=Mock(capture=lambda *_: SimpleNamespace(restore=restore))),
            }
            stack.enter_context(patch.dict(sys.modules, modules))
            stack.enter_context(patch.dict(serve.os.environ, OMNIGIBSON_GPU_ID="0"))
            stack.enter_context(patch.object(sys, "argv", ["robot.serve.py", "--session", session]))
            stack.enter_context(patch.object(serve, "SkillAPI", return_value=api))
            stack.enter_context(patch.object(api, "run_one", side_effect=poll))
            stack.enter_context(patch.multiple(serve, frame_camera=Mock(), prepare_streaming=Mock(),
                                              enable_streaming=lambda: {}, signal=Mock(),
                                              time=Mock(monotonic=Mock(side_effect=[0., 1., 1.]))))
            publisher = stack.enter_context(patch.object(api, "set_state", wraps=api.set_state))
            serve.main()
            samples = [call.kwargs for call in publisher.call_args_list if "pose" in call.kwargs]
            self.assertEqual(len(samples), 2)  # startup and recovered scene
            for sample in samples:
                self.assertTrue(sample["ready"])
                self.assertEqual(sample["objects"]["sample_id"], sample["pose"]["sample_id"])
                self.assertEqual(sample["images"]["wrist"], b"wrist")
            self.assertEqual([r["status"] for r in records], ["failed", "failed", "succeeded"])
            self.assertIn("load_scene_state", records[0]["error"]["message"])
            self.assertIn("bad transform", records[0]["error"]["message"])
            self.assertIn("robot_upright", records[1]["error"]["message"])
            self.assertIn("can_on_source_table", records[1]["error"]["message"])
            self.assertEqual(records[2]["result"]["reset_count"], 1)
            self.assertEqual(len((Path(session) / "reset_events.jsonl").read_text().splitlines()), 3)
