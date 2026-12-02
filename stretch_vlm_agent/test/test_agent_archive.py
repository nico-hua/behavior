import base64
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from agent.archive import MessageArchive


def camera_block(data):
    return {"type": "image_url", "image_url": {"url":
            "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")}}


class TestMessageArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "task-id"
        self.log = self.root / "messages.jsonl"
        self.key = "api-test-sensitive"
        self.archive = MessageArchive(self.root, self.key)

    def rows(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_sequence_original_frames_and_tool_roundtrip(self):
        self.archive.append({"role": "system", "content": "prompt"}, 0)
        self.archive.append({"role": "user", "content": "where is the can?"}, 0)
        head = b"\xff\xd8head\xff\xd9"
        wrist = b"\xff\xd8wrist\xff\xd9"
        obs = {"role": "user", "content": [{"type": "text", "text": "HEAD sample 10"},
                                           camera_block(head), {"type": "text", "text": "WRIST sample 10"},
                                           camera_block(wrist)]}
        self.archive.append(obs, 0, images={1: ("head", head), 3: ("wrist", wrist)})
        call = {"id": "123", "type": "function", "function": {"name": "look", "arguments": "{}"}}
        self.archive.append({"role": "assistant", "content": None, "tool_calls": [call]}, 1)
        self.archive.append({"role": "tool", "tool_call_id": "123", "content": '{"status":"succeeded"}'}, 1)
        self.archive.append(obs, 1, images={1: ("head", head), 3: ("wrist", wrist)})
        self.archive.append({"role": "assistant", "content": "I see the can"}, 2)

        rows = self.rows()
        self.assertEqual([r["seq"] for r in rows], list(range(1, 8)))
        self.assertEqual([r["step"] for r in rows], [0, 0, 0, 1, 1, 1, 2])
        self.assertTrue(all(r["at"] for r in rows))
        self.assertEqual(rows[3]["tool_calls"][0]["id"], rows[4]["tool_call_id"])
        self.assertEqual(rows[6]["content"], "I see the can")
        paths = set()
        for row in (rows[2], rows[5]):
            for i, (camera, data) in enumerate((("head", head), ("wrist", wrist))):
                block = row["content"][2 * i + 1]
                self.assertEqual((block["type"], block["camera"]), ("image_path", camera))
                relative = Path(block["path"])
                self.assertEqual(relative.parent, Path("images"))
                self.assertEqual((self.root / relative).read_bytes(), data)
                paths.add(relative)
        self.assertEqual(len(paths), 4)
        self.assertEqual(obs["content"][1], camera_block(head))
        self.assertNotIn("base64", self.log.read_text(encoding="utf-8"))

    def test_secrets_and_private_fields_are_not_archived(self):
        self.archive.append({"role": "user", "content": self.key}, 0)
        self.archive.append({"role": "assistant", "reasoning_content": "PRIVATE-THOUGHT",
                             "content": None, "tool_calls": [{"id": "t", "type": "function",
                             "function": {"name": "look", "arguments": self.key}}]}, 1)
        self.archive.append({"role": "tool", "tool_call_id": "t",
                             "content": "data:image/jpeg;base64,abcd"}, 1)
        raw = self.log.read_text(encoding="utf-8")
        for value in (self.key, "PRIVATE-THOUGHT", "reasoning_content", "data:image/jpeg"):
            self.assertNotIn(value, raw)

    def test_missing_camera_and_bad_mapping_preserve_prior_rows(self):
        head_missing = {"type": "text", "text": "HEAD unavailable"}
        data = b"wrist jpeg"
        msg = {"role": "user", "content": [head_missing, camera_block(data)]}
        self.archive.append(msg, 0, images={1: ("wrist", data)})
        previous = self.log.read_bytes()
        for images in (None, {1: ("../other", data)}, {0: ("wrist", data)}):
            with self.subTest(images=images), self.assertRaises(ValueError):
                self.archive.append(msg, 1, images=images)
        self.assertEqual(self.log.read_bytes(), previous)
        self.assertEqual(len(list((self.root / "images").iterdir())), 1)
        self.assertEqual(self.rows()[0]["content"][0], head_missing)

    def test_failed_log_open_does_not_publish_images(self):
        data = b"head"
        msg = {"role": "user", "content": [camera_block(data)]}
        self.archive.append({"role": "user", "content": "keep me"}, 0)
        with patch.object(Path, "open", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.archive.append(msg, 1, images={0: ("head", data)})
        self.assertEqual([r["content"] for r in self.rows()], ["keep me"])
        self.assertEqual(list((self.root / "images").iterdir()), [])
        self.archive.append(msg, 1, images={0: ("head", data)})
        self.assertEqual(self.rows()[-1]["seq"], 2)

    def test_second_camera_write_failure_rolls_back_first_camera(self):
        data = b"head or wrist"
        msg = {"role": "user", "content": [camera_block(data), camera_block(data)]}
        images = {0: ("head", data), 1: ("wrist", data)}
        from agent.archive import _write_new

        def fail_second(path, data):
            if "wrist" in path.name:
                raise OSError("full")
            _write_new(path, data)

        with patch("agent.archive._write_new", side_effect=fail_second), self.assertRaises(OSError):
            self.archive.append(msg, 0, images=images)
        self.assertEqual(self.rows(), [])
        self.assertEqual(list((self.root / "images").iterdir()), [])
        self.archive.append(msg, 0, images=images)
        self.assertEqual(self.rows()[0]["seq"], 1)

    def test_conflicting_new_directory_preserves_existing_trace(self):
        self.archive.append({"role": "user", "content": "keep"}, 0)
        with self.assertRaises(FileExistsError):
            MessageArchive(self.root, self.key)
        self.assertEqual(self.rows()[0]["content"], "keep")
        if os.name == "posix":
            for path in (self.root, self.root / "images", self.log):
                self.assertEqual(path.stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
