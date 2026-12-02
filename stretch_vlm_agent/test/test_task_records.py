import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent.tasks import Problem, Tasks


class TaskRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = SimpleNamespace(runs_dir=self.root, api_key="test-key", configured=True,
                                      model="fixture", robot_url="unused")
        self.tasks = None
        self.addCleanup(self.close)

    def open(self, runner, factory=lambda _: object()):
        self.tasks = Tasks(self.config, runner, factory)
        return self.tasks

    def close(self):
        if self.tasks:
            self.tasks.close()
            self.tasks = None

    def read(self, uid, name):
        return json.loads((self.root / uid / name).read_text(encoding="utf-8"))

    def test_submission_and_terminal_snapshot_match_get_and_preserve_all_steps(self):
        finished = threading.Event()

        def runner(cfg, robot, instruction, emit):
            finished.wait(4)
            for i in range(260):
                emit({"event": "model_call", "step": i})
            return {"status": "succeeded", "answer": "结果 " + cfg.api_key}

        tasks = self.open(runner)
        self.addCleanup(finished.set)
        uid = tasks.submit("观察 test-key")["id"]
        submission = self.read(uid, "task.json")
        self.assertEqual(submission["id"], uid)
        self.assertEqual(submission["task"], "观察 [redacted]")
        self.assertEqual(submission["created_at"], tasks.get(uid)["created_at"])
        self.assertFalse((self.root / uid / "result.json").exists())
        finished.set()
        # The snapshot is published after all 260 event transactions finish.
        tasks.worker.join()
        actual = self.read(uid, "result.json")
        self.assertEqual(actual, tasks.get(uid))
        self.assertEqual(actual["answer"], "结果 [redacted]")
        self.assertEqual([s["step"] for s in actual["steps"]], list(range(260)))

    def test_base_adjustments_keep_signed_arguments_in_task_steps(self):
        def run(config, robot, instruction, emit):
            emit({"event": "tool_call", "tool": "move_base", "arguments": {"distance_m": -.10}})
            emit({"event": "tool_call", "tool": "rotate_base", "arguments": {"angle_deg": 10}})
            return {"status": "succeeded", "answer": "done"}

        tasks = self.open(run)
        uid = tasks.submit("adjust base")["id"]
        tasks.worker.join(6)
        self.assertEqual([s["arguments"] for s in tasks.get(uid)["steps"]],
                         [{"distance_m": -.10}, {"angle_deg": 10}])

    def test_cancel_running_is_idempotent_and_holds_slot_until_worker_stops(self):
        entered, release = threading.Event(), threading.Event()
        class Robot:
            def set_cancel_event(self, event):
                self.cancel = event

        def run(cfg, robot, instruction, emit):
            if instruction == "first":
                entered.set()
                release.wait(10)
                self.assertTrue(robot.cancel.is_set())
            else:
                self.assertFalse(robot.cancel.is_set())
            return {"status": "succeeded", "answer": "answer"}

        tasks = self.open(run, lambda _: Robot())
        self.addCleanup(release.set)
        uid = tasks.submit("first")["id"]
        self.assertTrue(entered.wait(5))
        first = tasks.cancel(uid)
        self.assertEqual(first["status"], "cancelling")
        self.assertEqual(first, tasks.cancel(uid))
        self.assertEqual(tasks.health()["active_task_id"], uid)
        with self.assertRaises(Problem) as busy:
            tasks.submit("busy")
        self.assertEqual(busy.exception.code, 409)
        release.set()
        tasks.worker.join()
        result = tasks.get(uid)
        self.assertEqual(result["status"], "cancelled")
        self.assertIsNotNone(result["ended_at"])
        self.assertEqual(tasks.cancel(uid), result)
        self.assertEqual(result, self.read(uid, "result.json"))
        self.assertEqual([s["event"] for s in result["steps"]], ["cancel_requested"])
        next_uid = tasks.submit("second")["id"]
        tasks.cancel(uid)
        tasks.worker.join()
        self.assertEqual(tasks.get(next_uid)["status"], "succeeded")
        with self.assertRaises(Problem) as done:
            tasks.cancel(next_uid)
        self.assertEqual(done.exception.code, 409)
        with self.assertRaises(Problem) as unknown:
            tasks.cancel("0" * 32)
        self.assertEqual(unknown.exception.code, 404)

    def test_cancel_queued_never_starts_runner(self):
        tasks = self.open(lambda *_: self.fail("cancelled task ran"))
        thread_start = threading.Thread.start
        with patch.object(threading.Thread, "start"):
            uid = tasks.submit("queued")["id"]
        try:
            self.assertEqual(tasks.cancel(uid)["status"], "cancelling")
        finally:
            thread_start(tasks.worker)
        tasks.worker.join()
        result = tasks.get(uid)
        self.assertEqual(result["status"], "cancelled")
        self.assertIsNone(result["started_at"])

    def test_uncertain_action_after_cancel_remains_incomplete(self):
        entered, finish = threading.Event(), threading.Event()
        def run(*_):
            entered.set()
            finish.wait(10)
            return {"status": "incomplete", "error": "unknown_action_result"}

        tasks = self.open(run)
        self.addCleanup(finish.set)
        uid = tasks.submit("move")["id"]
        self.assertTrue(entered.wait(5))
        self.assertEqual(tasks.cancel(uid)["status"], "cancelling")
        finish.set()
        tasks.worker.join()
        result = tasks.get(uid)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["error"], "unknown_action_result")

    def test_restart_backfills_and_handles_interrupted_tasks_without_replaying(self):
        def no_replay(*_):
            raise AssertionError("must never replay historical tasks")

        self.open(no_replay)
        self.close()
        done, active, cancelling = "a"*32, "b"*32, "c"*32
        with closing(sqlite3.connect(self.root / "tasks.sqlite3")) as db, db:
            for uid, status in [(done, "succeeded"), (active, "running"), (cancelling, "cancelling")]:
                db.execute("INSERT INTO tasks(id,task,status,created_at) VALUES(?,?,?,?)",
                           (uid, "历史任务", status, "old"))
        (self.root / active).mkdir()
        (self.root / active / "result.json").write_text('{"status":"running"}')
        self.open(no_replay)
        for uid in (done, active, cancelling):
            self.assertEqual(self.read(uid, "result.json"), self.tasks.get(uid))
            self.assertEqual(self.read(uid, "task.json")["task"], "历史任务")
            self.assertIsNone(self.read(uid, "result.json")["message_log"])
            self.assertFalse((self.root / uid / "images").exists())
        self.assertEqual(self.tasks.get(active)["status"], "incomplete")
        self.assertIsNotNone(self.tasks.get(active)["error"])
        self.assertEqual(self.tasks.get(cancelling)["status"], "incomplete")
        self.assertFalse(self.tasks.health()["busy"])
        self.close()
        survivor = self.root / done / "result.json"
        stamp = survivor.stat().st_mtime_ns
        (self.root / active / "task.json").unlink()
        self.open(no_replay)
        self.assertEqual(survivor.stat().st_mtime_ns, stamp)
        self.assertEqual(self.read(active, "task.json")["id"], active)

    def test_worker_start_failure_saved_as_terminal_result(self):
        tasks = self.open(lambda *_: self.fail("worker unexpectedly ran"))
        uid = "c" * 32
        with patch("agent.tasks.uuid.uuid4", return_value=SimpleNamespace(hex=uid)), \
             patch("threading.Thread.start", side_effect=RuntimeError("startup error")):
            with self.assertRaises(Problem):
                tasks.submit("look")
        self.assertEqual(self.read(uid, "result.json"), tasks.get(uid))
        self.assertEqual(self.read(uid, "result.json")["status"], "failed")

    def test_restart_republishes_if_final_write_failed_after_rename(self):
        proceed = threading.Event()
        tasks = self.open(lambda *_: (proceed.wait(4), {"status":"succeeded","answer":"done"})[1])
        self.addCleanup(proceed.set)
        uid = tasks.submit("fixture")["id"]
        with patch("agent.tasks._sync_directory", side_effect=OSError("cannot sync")):
            proceed.set()
            tasks.worker.join(5)
        self.assertEqual(tasks.get(uid)["status"], "failed")
        self.close()
        self.open(lambda *_: self.fail("must not replay"))
        self.assertEqual(self.read(uid, "result.json"), self.tasks.get(uid))

    def test_archive_error_after_action_visible_and_missing_result_repaired_at_restart(self):
        committed = []
        proceed = threading.Event()

        def runner(cfg, robot, instruction, emit):
            proceed.wait(4)
            committed.append(instruction)
            emit({"event":"tool_result", "step":1, "action_id":"action-id"})
            return {"status":"succeeded", "answer":"done"}

        tasks = self.open(runner)
        self.addCleanup(proceed.set)
        uid = tasks.submit("execute")["id"]
        target = self.root / uid / "result.json"
        target.mkdir()  # a collision must survive and may not cause a robot retry
        proceed.set()
        tasks.worker.join(5)
        row = tasks.get(uid)
        self.assertEqual(row["status"], "failed")
        self.assertIn("result.json", row["error"])
        self.assertEqual(row["steps"][-1]["action_id"], "action-id")
        self.assertTrue(target.is_dir())
        self.close()
        target.rmdir()
        self.open(runner)
        self.assertEqual(self.read(uid, "result.json"), self.tasks.get(uid))
        self.assertEqual(committed, ["execute"])


if __name__ == "__main__":
    unittest.main()
