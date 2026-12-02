import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import record_trial as recorder


class Sources:
    def __init__(self, args):
        self.lock = threading.Lock()
        self.frames = {key: object() for key in recorder.PANELS}
        self.counts = {key: 1 for key in self.frames}
        self.first, self.last, self.errors = {}, {}, {}

    def start(self):
        pass

    def close(self):
        pass


class Video:
    def __init__(self, sources, args, directory):
        self.tmp = directory / "trial.partial.mp4"
        self.final = directory / "trial.mp4"
        self.error, self.started_at = None, None
        self.frames, self.step, self.action = 1, 0, "observe"

    def start(self):
        self.started_at = recorder.utc()
        self.tmp.write_bytes(b"pre-roll + task")
        (self.tmp.parent / "encoder.log").write_text("encoded")

    def update(self, row):
        self.status = row["status"]

    def close(self):
        if self.tmp.exists():
            self.tmp.replace(self.final)


class RecordingLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runs = Path(self.temp.name) / "tasks"
        self.runs.mkdir()
        self.task_id = "a"*32
        self.task_dir = self.runs / self.task_id
        self.accepted = self.finished = False
        self.fail_poll = False
        self.terminal_status = "succeeded"
        self.args = SimpleNamespace(runs_dir=self.runs, output_dir=None, task="查看蓝桌", fps=5,
            source_timeout=3, postroll=3, timeout=5, agent_url="http://127.0.0.1:18765")

    def http(self, url, data=None, timeout=8):
        if url == self.args.agent_url + "/agent/health":
            return 200, {"configured": True, "busy": False}
        if data is not None:
            self.assertEqual(url, self.args.agent_url + "/tasks")
            self.assertFalse(self.accepted)
            self.accepted = True
            if self.task_id == "a"*32:
                self.task_dir.mkdir(exist_ok=True)
                (self.task_dir / "task.json").write_text('{"task":"example"}')
            return 202, {"id": self.task_id}
        self.assertEqual(url, self.args.agent_url + "/tasks/" + self.task_id)
        if not (self.task_dir / "recording" / "preserve").is_file():
            self.assertTrue((self.task_dir / "recording" / "recording.json").is_file())
        if self.fail_poll:
            raise ValueError("bad status reply")
        self.finished = True
        result = {"id": self.task_id, "status":self.terminal_status}
        (self.task_dir / "result.json").write_text(json.dumps(result))
        return 200, result

    def run_recording(self):
        with patch.object(recorder, "request_json", side_effect=self.http), \
             patch.object(recorder, "Sources", Sources), patch.object(recorder, "Video", Video), \
             patch.object(recorder.time, "sleep"), redirect_stdout(io.StringIO()):
            return recorder.record(self.args)

    def test_recording_published_once_under_accepted_task(self):
        self.assertEqual(self.run_recording(), 0)
        path = self.task_dir / "recording"
        report = json.loads((path / "recording.json").read_text(encoding="utf-8"))
        self.assertEqual(report["task_id"], self.task_id)
        self.assertEqual((path / report["video"]).read_bytes(), b"pre-roll + task")
        self.assertEqual({f.name for f in path.iterdir()}, {"trial.mp4","encoder.log","recording.json"})
        self.assertEqual(list(self.runs.iterdir()), [self.task_dir])
        self.assertTrue(self.finished)

    def test_no_overwrite_and_invalid_receipt_keeps_failed_recording(self):
        self.task_dir.mkdir()
        existing = self.task_dir / "recording"
        existing.mkdir()
        (existing / "preserve").write_bytes(b"previous")
        self.assertEqual(self.run_recording(), 1)
        self.assertEqual(list(existing.iterdir()), [existing / "preserve"])
        self.assertTrue(self.finished)
        self.task_id = "../../../../escape"
        self.accepted = False
        self.assertEqual(self.run_recording(), 1)
        attempts = [d for d in self.runs.iterdir() if d != self.task_dir]
        self.assertEqual(len(attempts), 2)
        self.assertTrue(all(json.loads((d / "recording.json").read_text(encoding="utf-8"))["error"] for d in attempts))
        self.assertTrue(all((d / "trial.mp4").is_file() for d in attempts))

    def test_failed_task_still_publishes_the_finished_mp4(self):
        self.terminal_status = "failed"
        self.assertEqual(self.run_recording(), 1)
        output = self.task_dir / "recording"
        self.assertTrue((output / "trial.mp4").is_file())
        report = json.loads((output / "recording.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertIsNone(report["error"])

    def test_failed_publish_preserves_staged_video_and_marks_canonical_manifest(self):
        with patch.object(recorder.os, "link", side_effect=OSError("injected publish failure")):
            self.assertEqual(self.run_recording(), 1)
        marker = self.task_dir / "recording" / "recording.json"
        report = json.loads(marker.read_text(encoding="utf-8"))
        self.assertIn("injected publish failure", report["error"])
        self.assertIsNone(report["video"])
        stage = Path(report["staging_dir"])
        self.assertTrue((stage / "trial.mp4").is_file())
        self.assertEqual(json.loads((stage / "recording.json").read_text(encoding="utf-8"))["video"], "trial.mp4")

    def test_close_terminates_unresponsive_encoder_and_joins_before_publish(self):
        from unittest.mock import Mock
        video = recorder.Video.__new__(recorder.Video)
        video.stop = threading.Event()
        video.thread = Mock()
        video.thread.is_alive.side_effect = [True, False]
        video.process = Mock()
        video.process.poll.return_value = None
        video.error = None
        video.close()
        video.process.kill.assert_called_once_with()
        self.assertEqual(video.thread.join.call_count, 2)
        self.assertTrue(video.error)

    def test_poll_failure_still_keeps_recording_in_accepted_task(self):
        self.fail_poll = True
        self.assertEqual(self.run_recording(), 1)
        output = self.task_dir / "recording"
        self.assertIn("bad status reply",json.loads((output / "recording.json").read_text(encoding="utf-8"))["error"])
        self.assertTrue((output / "trial.mp4").is_file())

    def test_explicit_export_preserves_canonical_and_existing_user_files(self):
        self.args.output_dir = Path(self.temp.name) / "export"
        self.args.output_dir.mkdir()
        capture = self.args.output_dir / "record.log"
        capture.write_text("started")
        self.assertEqual(self.run_recording(), 0)
        self.assertEqual(capture.read_text(),"started")
        self.assertEqual((self.args.output_dir / "trial.mp4").read_bytes(),(self.task_dir/"recording"/"trial.mp4").read_bytes())
        self.assertTrue((self.args.output_dir / "result.json").is_file())
        self.accepted = False
        with self.assertRaises(FileExistsError):
            self.run_recording()
        self.assertFalse(self.accepted)
