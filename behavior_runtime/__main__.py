"""Start a controller and optionally its dedicated OmniGibson process."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from uuid import uuid4

import uvicorn

from . import ROOT
from .api import create_app
from .config import DEFAULT_SCENE, load_scene
from robot_agent.config import AgentConfig, DEFAULT_ENV_FILE, read_env
from central_planner.fleet import Planner


def port(text):
    value = int(text)
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("port outside 1..65535")
    return value


def parse(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=["serve", "check"])
    cli.add_argument("--scene", type=Path, default=DEFAULT_SCENE)
    cli.add_argument("--records", type=Path, default=ROOT / "records")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=port, default=18080)
    cli.add_argument("--sim-port", type=port, default=18765)
    cli.add_argument("--attach", action="store_true", help="use an already running simulator")
    cli.add_argument("--gpu", type=int, default=int(os.getenv("OMNIGIBSON_GPU_ID", "1")))
    cli.add_argument("--webrtc-ip", help="IPv4 address reachable from Isaac Sim WebRTC Streaming Client")
    cli.add_argument("--signal-port", type=port)
    cli.add_argument("--media-port", type=port)
    cli.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                     help="planner and robot model settings (default: repository .env)")
    cli.add_argument("--planner-use-vlm", action="store_true",
                     help="use the same VLM endpoint and credentials for the central planner")
    args = cli.parse_args(argv)
    if args.port == args.sim_port or args.gpu < 0:
        cli.error("use distinct ports and a non-negative GPU index")
    return args


def load_models(path, *, planner_use_vlm=False):
    """Build both clients from one file without sharing credentials implicitly."""
    data = read_env(path)
    vlm = AgentConfig.from_values(data)
    if planner_use_vlm:
        if not vlm.configured:
            raise ValueError("--planner-use-vlm requires a configured VLM")
        return vlm, Planner(vlm.base_url, vlm.model, vlm.api_key), vlm.api_key
    url = data.get("PLANNER_BASE_URL", "").strip()
    model = data.get("PLANNER_MODEL", "").strip()
    if not (url and model):
        return vlm, None, ""
    key = data.get("PLANNER_API_KEY", "").strip()
    planner = Planner(url, model, key, timeout=float(data.get("PLANNER_TIMEOUT", "90")),
                      json_mode=data.get("PLANNER_JSON_MODE", "").strip().lower() in ("true", "1"))
    return vlm, planner, key


def sim_environment(args, directory):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VLM_", "PLANNER_"))}
    env.update(BEHAVIOR_CONTROLLER_PID=str(os.getpid()), OMNIGIBSON_GPU_ID=str(args.gpu),
               OMNIGIBSON_HEADLESS="1", TORCH_COMPILE_DISABLE="1",
               OPENBLAS_NUM_THREADS="2", OMP_NUM_THREADS="4", PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
               STRETCH_OVERVIEW_FILE=str(directory / "overview.jpg"))
    for key, value in (("IP", args.webrtc_ip), ("SIGNAL_PORT", args.signal_port), ("MEDIA_PORT", args.media_port)):
        if value is not None:
            env["STRETCH_WEBRTC_" + key] = str(value)
    return env


def launch(args, directory):
    import fcntl
    locks = ROOT / "runtime"
    locks.mkdir(exist_ok=True)
    directory.mkdir(parents=True, mode=0o700)
    with (locks / f"gpu-{args.gpu}.lock").open("a") as lock, (directory / "console.log").open("ab") as output:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"GPU {args.gpu} reserved by another simulator") from None
        return subprocess.Popen(
            [sys.executable, "-Bu", "-m", "behavior_runtime.simulation", "--scene", str(args.scene.resolve()),
             "--session", str(directory), "--port", str(args.sim_port)],
            stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=ROOT,
            env=sim_environment(args, directory), pass_fds=(lock.fileno(),), start_new_session=True)


async def serve_http(server):
    # Uvicorn replays captured signals after ASGI shutdown. A default SIGTERM
    # handler would terminate Python before it could reap the owned simulator.
    def request_stop(*_):
        server.should_exit = True

    saved = {s: signal.signal(s, request_stop) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        await server.serve()
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


async def serve(args, scene):
    config, planner, key = load_models(args.env_file, planner_use_vlm=args.planner_use_vlm)
    session = None if args.attach else uuid4().hex
    root = args.records.resolve()
    app = create_app(scene, root, planner=planner, config=config, session=session,
                     sim_url=f"http://127.0.0.1:{args.sim_port}", secrets=(key,))
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, workers=1))
    process = watcher = None
    if session:
        directory = root / "sessions" / session
        process = launch(args, directory)
        print(f"Simulation PID {process.pid}, log {directory / 'console.log'}", flush=True)

        async def watch():
            while process.poll() is None:
                await asyncio.sleep(.5)
            server.should_exit = True

        watcher = asyncio.create_task(watch())
    try:
        await serve_http(server)
        if process and process.poll() is not None:
            raise RuntimeError(f"Simulator exited ({process.returncode}), inspect {directory / 'console.log'}")
        if not server.started:
            raise RuntimeError("API did not start")
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if process and process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=40)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main(argv=None):
    args = parse(argv)
    scene = load_scene(args.scene)
    if args.command == "check":
        print(json.dumps({"scene_id": scene.id, "digest": scene.digest, "objects": list(scene.objects),
                          "robots": list(scene.robots), "profiles": list(scene.profiles)}, ensure_ascii=False))
        return
    asyncio.run(serve(args, scene))


if __name__ == "__main__":
    main()
