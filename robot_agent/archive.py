"""Durable per-task chat transcript with camera frames stored next to it."""
import base64
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path


_DATA_IMAGE = re.compile(r"data:image/[^\s,]+,[A-Za-z0-9+/=]+", re.IGNORECASE)


def _sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_new(path, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        path.unlink(missing_ok=True)
        raise


class MessageArchive:
    """One writer owns this directory for the lifetime of a single task."""

    def __init__(self, directory: Path, secret: str):
        self.directory = Path(directory)
        self.images = self.directory / "images"
        self.log = self.directory / "messages.jsonl"
        self.requests = self.directory / "requests.jsonl"
        self.secret = secret
        self.seq = 0
        self.directory.mkdir(mode=0o700)
        try:
            self.images.mkdir(mode=0o700)
            _write_new(self.log, b"")
            _write_new(self.requests, b"")
            _sync_directory(self.directory)
            _sync_directory(self.directory.parent)
        except OSError:
            self.requests.unlink(missing_ok=True)
            self.log.unlink(missing_ok=True)
            if self.images.exists():
                self.images.rmdir()
            self.directory.rmdir()
            raise

    def _clean(self, value):
        if isinstance(value, str):
            if self.secret:
                value = value.replace(self.secret, "[redacted]")
            return _DATA_IMAGE.sub("[image]", value)
        if isinstance(value, list):
            return [self._clean(item) for item in value]
        if isinstance(value, dict):
            return {self._clean(k): self._clean(v) for k, v in value.items() if k != "reasoning_content"}
        return value

    def record_request(self, payload, step, image_placeholder):
        """Replay via the transcript prefix plus the image blocks retained for this request."""
        messages = payload["messages"]
        if len(messages) != self.seq:
            raise ValueError("Request does not match the message archive")
        visible = [i for i, m in enumerate(messages, 1) if isinstance(m.get("content"), list)
                   and any(block.get("type") == "image_url" for block in m["content"])]
        row = {k: self._clean(v) for k, v in payload.items() if k != "messages"}
        row.update(step=step, message_count=self.seq, visible_image_messages=visible,
                   image_placeholder=image_placeholder)
        data = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        with self.requests.open("ab", buffering=0) as log:
            if log.write(data) != len(data):
                raise OSError("Short request archive write")
            os.fsync(log.fileno())

    def append(self, message, step, *, images=None):
        """Add a chat message with each image_url supplied as (camera name, original JPEG)."""
        seq = self.seq + 1
        row = {"seq": seq, "step": step,
               "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
               "role": message["role"]}
        for key in ("tool_calls", "tool_call_id", "name"):
            if key in message:
                row[key] = self._clean(message[key])

        frames = dict(images or {})
        files = {}
        content = message.get("content")
        if isinstance(content, list):
            blocks = []
            for index, block in enumerate(content):
                if block.get("type") != "image_url":
                    blocks.append(self._clean(block))
                    continue
                if index not in frames:
                    raise ValueError("Missing source frame for an image block")
                camera, data = frames.pop(index)
                if (not isinstance(camera, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", camera)
                        or not isinstance(data, bytes) or not data):
                    raise ValueError("Invalid camera frame")
                url = block.get("image_url", {}).get("url")
                if url != "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"):
                    raise ValueError("Camera frame differs from the message image")
                relative = f"images/{seq:06d}-{camera}.jpg"
                if relative in files:
                    raise ValueError("Duplicate camera in a single observation")
                files[relative] = data
                blocks.append({"type": "image_path", "camera": camera, "path": relative})
            row["content"] = blocks
        elif "content" in message:
            row["content"] = self._clean(content)
        if frames:
            raise ValueError("Source frames do not match message image blocks")

        line = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        # Commit the record only after its images are durable. Keep images if even a
        # rollback fails, so any surviving complete record still has its references.
        with self.log.open("r+b", buffering=0) as ledger:
            previous = ledger.seek(0, os.SEEK_END)
            written = []
            try:
                for relative, data in files.items():
                    path = self.directory / relative
                    _write_new(path, data)
                    written.append(path)
                if written:
                    _sync_directory(self.images)
                if ledger.write(line) != len(line):
                    raise OSError("Short message archive write")
                os.fsync(ledger.fileno())
            except OSError:
                ledger.truncate(previous)
                os.fsync(ledger.fileno())
                for path in written:
                    path.unlink(missing_ok=True)
                raise
        self.seq = seq
