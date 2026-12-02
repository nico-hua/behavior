"""Record a real Stretch VLM task with the overview and both onboard cameras."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener

from agent.main import AgentConfig
from PIL import Image, ImageDraw, ImageFont, ImageOps


TERMINAL = {"succeeded", "failed", "incomplete", "cancelled"}
SIZE = (1280, 720)
PANELS = {
    "overview": (8, 53, 846, 681),
    "head": (854, 53, 1272, 366),
    "wrist": (854, 369, 1272, 682),
}


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def request_json(url, data=None, timeout=8):
    headers = {"Content-Type": "application/json"}
    req = Request(url, data=None if data is None else json.dumps(data, ensure_ascii=False).encode(), headers=headers)
    with build_opener(ProxyHandler({})).open(req, timeout=timeout) as response:
        return response.status, json.load(response)


def encoder_path():
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError("Install ffmpeg with libx264 support in the recording environment") from exc


def load_font(size):
    candidates = ["/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                  "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf"]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


class Sources:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.frames = {}
        self.errors = {}
        self.counts = Counter()
        self.first = {}
        self.last = {}
        self.stop = threading.Event()
        self.threads = []

    def start(self):
        for name in PANELS:
            thread = threading.Thread(target=self._capture, args=(name,), daemon=True)
            self.threads.append(thread)
            thread.start()

    def _capture(self, name):
        opener = build_opener(ProxyHandler({}))
        last_id = None
        while not self.stop.is_set():
            tick = time.monotonic()
            try:
                if name == "overview":
                    with self.args.overview_file.open("rb") as stream:
                        stamp = str(os.fstat(stream.fileno()).st_mtime_ns)
                        raw = stream.read()
                else:
                    with opener.open(f"{self.args.robot_url}/cameras/{name}", timeout=2) as r:
                        stamp = r.headers.get("X-Sample-Id") or r.headers.get("X-Captured-At")
                        raw = r.read()
                if stamp is None or stamp != last_id:
                    with Image.open(BytesIO(raw)) as img:
                        image = img.convert("RGB")
                    x1, y1, x2, y2 = PANELS[name]
                    image = ImageOps.contain(image, (x2-x1, y2-y1), Image.Resampling.BILINEAR)
                    with self.lock:
                        self.frames[name] = (image, time.monotonic())
                        self.counts[name] += 1
                        self.first.setdefault(name, utc())
                        self.last[name] = utc()
                    last_id = stamp
                with self.lock:
                    self.errors.pop(name, None)
            except Exception as exc:
                with self.lock:
                    self.errors[name] = f"{type(exc).__name__}: {exc}"[:240]
            self.stop.wait(max(.01, 1/self.args.fps - (time.monotonic()-tick)))

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(3)


class Video:
    def __init__(self, sources, args, output):
        self.sources, self.args = sources, args
        self.status = "preparing"
        self.action = "waiting for task submission"
        self.step = "-"
        self.stop = threading.Event()
        self.started = threading.Event()
        self.error = None
        self.frames = 0
        self.thread = None
        self.process = None
        self.start_time = None
        self.started_at = None
        self.font = load_font(19)
        self.small = load_font(15)
        self.output = output
        self.tmp = output / "trial.partial.mp4"
        self.final = output / "trial.mp4"

    def compose(self, elapsed):
        image = Image.new("RGB", SIZE, "#101418")
        draw = ImageDraw.Draw(image)
        draw.text((10, 7), "Stretch VLM  |  " + self.args.task[:78], font=self.font, fill="white")
        with self.sources.lock:
            frames = self.sources.frames.copy()
            errors = self.sources.errors.copy()
        for name, (x1, y1, x2, y2) in PANELS.items():
            if name in frames:
                img, t = frames[name]
                image.paste(img, (x1+(x2-x1-img.width)//2, y1+(y2-y1-img.height)//2))
                age = time.monotonic()-t
                marker = f"  STALE {age:.1f}s" if age > 2 or name in errors else ""
            else:
                marker = "  UNAVAILABLE"
            label = name.upper() + marker
            box = draw.textbbox((x1+5, y1+3), label, font=self.small)
            draw.rectangle((x1, y1, box[2]+5, box[3]+3), fill="#182630")
            draw.text((x1+5, y1+3), label, font=self.small, fill="white")
        draw.text((10, 687), f"{elapsed:6.1f}s   |   {self.status}   |   step {self.step}   |   {self.action}",
                  font=self.font, fill="#def0e8")
        return image.tobytes()

    def start(self):
        self.ffmpeg = encoder_path()
        self.thread = threading.Thread(target=self._encode, daemon=True)
        self.thread.start()
        if not self.started.wait(12) or self.error:
            raise RuntimeError(self.error or "Video writer did not start")

    def _encode(self):
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
               "-pixel_format", "rgb24", "-video_size", "1280x720", "-framerate", str(self.args.fps),
               "-i", "pipe:0", "-an", "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
               "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.tmp)]
        try:
            with (self.output / "encoder.log").open("wb") as log:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log)
                self.process = proc
                try:
                    self.start_time, self.started_at = time.monotonic(), utc()
                    while True:
                        elapsed = time.monotonic()-self.start_time
                        target = int(elapsed*self.args.fps)+1
                        if target > self.frames:
                            pixels = self.compose(elapsed)
                            while self.frames < target:
                                proc.stdin.write(pixels)
                                self.frames += 1
                            self.started.set()
                        if self.stop.is_set():
                            break
                        self.stop.wait(max(.001, self.frames/self.args.fps - (time.monotonic()-self.start_time)))
                finally:
                    try:
                        proc.stdin.close()
                    finally:
                        try:
                            code = proc.wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                            raise RuntimeError("Video encoder stalled while closing")
                if code != 0:
                    raise RuntimeError(f"ffmpeg exited with {code}; see encoder.log")
            self.tmp.replace(self.final)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self.started.set()

    def update(self, row):
        self.status = row.get("status", "unknown")
        events = row.get("steps", [])
        if events:
            self.step = events[-1].get("step", self.step)
        for event in reversed(events):
            if event.get("event") in ("tool_result", "tool_call"):
                self.action = event.get("tool", "?") + "  " + event.get("status", "requested")
                break

    def close(self):
        self.stop.set()
        if self.thread is None:
            return True
        self.thread.join(40)
        if self.thread.is_alive():
            self.error = "Video writer stalled during shutdown"
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
            self.thread.join(10)
        return not self.thread.is_alive()


def reserve_export(path):
    """Allow an operator's existing directory/log, but never overwrite a trial."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("trial.mp4", "trial.partial.mp4", "task.json", "result.json", "encoder.log"):
        if os.path.lexists(path / name):
            raise FileExistsError(path / name)
    with (path / "recording.json").open("x", encoding="utf-8") as marker:
        json.dump({"state": "preparing", "started_at": utc()}, marker)


def reserve_recording(runs, task_id, stage):
    if not isinstance(task_id, str) or not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise ValueError("Agent returned an invalid task ID")
    task_dir = runs / task_id
    if task_dir.is_symlink() or not task_dir.is_dir():
        raise FileNotFoundError("Task directory missing. Check --runs-dir against the Agent's AGENT_RUNS_DIR.")
    directory = task_dir / "recording"
    directory.mkdir(mode=0o700)
    write_json(directory / "recording.json", {"task_id": task_id, "state": "recording",
                                             "staging_dir": str(stage)})
    return directory


def export_recording(directory, export, report):
    files = [directory / n for n in ("encoder.log", "trial.mp4", "trial.partial.mp4")]
    if directory.name == "recording":
        files.extend(directory.parent / n for n in ("task.json", "result.json"))
    for source in files:
        if source.is_file():
            with source.open("rb") as reader, (export / source.name).open("xb") as writer:
                shutil.copyfileobj(reader, writer)
    write_json(export / "recording.json", report)


def record(args):
    runs = (args.runs_dir or AgentConfig.load().runs_dir).resolve()
    runs.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.output_dir is not None:
        reserve_export(args.output_dir)
    output = Path(tempfile.mkdtemp(prefix=".recording-pending-", dir=runs))
    marker = output / "recording.json"
    write_json(marker, {"task": args.task, "state": "preparing", "started_at": utc()})
    print("Recording staging directory:", output, flush=True)
    directory = None
    sources = Sources(args)
    video = Video(sources, args, output)
    result = None
    error = None
    task_id = None
    submitted_at = None
    terminal_at = None
    post_attempted = False
    try:
        _, health = request_json(args.agent_url + "/agent/health")
        if not health.get("configured") or health.get("busy"):
            raise RuntimeError("Task service must be configured and idle before recording")
        sources.start()
        deadline = time.monotonic()+args.source_timeout
        while time.monotonic() < deadline:
            with sources.lock:
                if all(name in sources.frames for name in PANELS):
                    break
            time.sleep(.1)
        else:
            raise RuntimeError(f"Timed out waiting for camera sources before submission: {sources.errors}")
        video.start()
        time.sleep(1)
        if video.error:
            raise RuntimeError(video.error)
        video.status = "submitting"
        submitted_at = utc()
        post_attempted = True
        code, receipt = request_json(args.agent_url+"/tasks", {"task": args.task})
        if code != 202 or not receipt.get("id"):
            raise RuntimeError(f"Unexpected task submission response ({code})")
        task_id = receipt["id"]
        write_json(marker, {"state": "submitted", "task_id": task_id, "task": args.task,
                            "submitted_at": submitted_at})
        try:
            directory = reserve_recording(runs, task_id, output)
        except OSError as exc:
            # The task is already running. Continue capturing to the private directory.
            error = f"Cannot reserve recording directory: {exc}"
            print(error, file=sys.stderr, flush=True)
        print("Task accepted:", task_id, flush=True)
        deadline = time.monotonic()+args.timeout
        last_output = 0
        while time.monotonic() < deadline:
            if video.error:
                raise RuntimeError(video.error)
            try:
                _, result = request_json(args.agent_url+"/tasks/"+task_id, timeout=4)
            except OSError as exc:
                video.status = "waiting for task status"
                print("Task status temporarily unavailable:", type(exc).__name__, flush=True)
                time.sleep(.5)
                continue
            if result.get("id") != task_id:
                raise ValueError("Task status reply has a different task ID")
            video.update(result)
            if time.monotonic()-last_output >= 10 or video.status in TERMINAL:
                print(f"{video.status} | step {video.step} | {video.action}", flush=True)
                last_output = time.monotonic()
            if result["status"] in TERMINAL:
                terminal_at = utc()
                break
            time.sleep(.4)
        else:
            raise TimeoutError(f"Recording timed out. Check existing task {task_id}.")
        time.sleep(args.postroll)
    except (Exception, KeyboardInterrupt) as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        encoder_closed = video.close()
        sources.close()
        report = {"task_id": task_id, "task": args.task, "post_attempted": post_attempted,
                  "status": result.get("status") if result else None,
                  "started_at": video.started_at, "submitted_at": submitted_at, "terminal_at": terminal_at,
                  "ended_at": utc(), "fps": args.fps, "frames": video.frames,
                  "duration_seconds": video.frames/args.fps, "frame_size": list(SIZE),
                  "unique_camera_frames": dict(sources.counts), "first_capture_at": sources.first,
                  "last_capture_at": sources.last, "camera_errors_at_stop": sources.errors,
                  "video": video.final.name if video.final.exists() else None,
                  "error": error or video.error}
        write_json(marker, report)
        if directory is not None:
            try:
                if encoder_closed is False:
                    raise OSError("Video encoder is still using the staging directory")
                # Link closed media exclusively; the manifest is the commit point.
                for path in output.iterdir():
                    if path != marker:
                        os.link(path, directory / path.name)
                write_json(directory / "recording.json", report)
            except OSError as exc:
                report["error"] = f"Cannot publish recording: {exc}"
                write_json(marker, report)
                write_json(directory / "recording.json", {**report, "staging_dir": str(output), "video": None})
                directory = output
            else:
                for path in output.iterdir():
                    path.unlink()
                output.rmdir()
        else:
            directory = output
        if args.output_dir is not None and encoder_closed is not False:
            export_recording(directory, args.output_dir, report)
        print("Recording directory:", directory, flush=True)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if not report["error"] and report["status"] == "succeeded" else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--robot-url", default="http://127.0.0.1:18765", type=lambda u: u.rstrip("/"))
    p.add_argument("--agent-url", default="http://127.0.0.1:18765", type=lambda u: u.rstrip("/"))
    p.add_argument("--overview-file", required=True, type=Path)
    p.add_argument("--task", required=True)
    p.add_argument("--runs-dir", type=Path, help="Task archive root (default: AgentConfig.runs_dir)")
    p.add_argument("--output-dir", type=Path, help="Also export a copy to this directory")
    p.add_argument("--fps", type=int, default=5)
    p.add_argument("--timeout", type=float, default=1200)
    p.add_argument("--postroll", type=float, default=3)
    p.add_argument("--source-timeout", type=float, default=40)
    args = p.parse_args()
    if not 1 <= args.fps <= 30 or min(args.timeout,args.source_timeout) <= 0 or args.postroll < 0:
        p.error("Set fps 1..30, positive timeouts, and nonnegative postroll")
    try:
        return record(args)
    except (OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
