"""Start a controller and optionally its dedicated OmniGibson process."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from uuid import uuid4

import uvicorn
from starlette.responses import JSONResponse

from . import ROOT
from .api import create_app
from .config import DEFAULT_SCENE, load_scene
from .sim.streaming_config import stream_address
from robot_agent.config import AgentConfig, DEFAULT_ENV_FILE, read_env
from central_planner.planner import Planner
from model_options import ModelOptions


def port(text):
    value = int(text)
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("port outside 1..65535")
    return value


def bind_host(text):
    """Validate a bare IP address or hostname without resolving it during check."""
    text = text.strip()
    if ":" in text or re.fullmatch(r"[0-9.]+", text):
        return str(ip_address(text))
    if len(text) > 253 or not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                                  for label in text.split(".")):
        raise argparse.ArgumentTypeError("expected a hostname or IP address without a port or prefix")
    return text.lower()


def parse(argv=None):
    """Return the effective CLI options without exposing model credentials."""
    return _parse_launch(argv)[0]


def _parse_launch(argv):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=["serve", "check"])
    cli.add_argument("--scene", type=Path, default=DEFAULT_SCENE)
    cli.add_argument("--seed", type=int, help="simulation seed (BEHAVIOR_SEED, default: 40)")
    cli.add_argument("--variant", choices=("default", "green", "red", "gray"), help="BEHAVIOR_VARIANT")
    cli.add_argument("--records", type=Path, default=ROOT / "records")
    cli.add_argument("--host", type=bind_host, help="console and API host (BEHAVIOR_HOST, default: 127.0.0.1)")
    cli.add_argument("--port", type=port, help="console and API port (BEHAVIOR_PORT, default: 18080)")
    cli.add_argument("--sim-port", type=port, default=18765)
    cli.add_argument("--attach", action="store_true", help="use an already running simulator")
    cli.add_argument("--gpu", type=int, help="GPU index (BEHAVIOR_GPU, default: 1)")
    cli.add_argument("--webrtc-ip", type=stream_address, help="streaming client IPv4 endpoint (BEHAVIOR_WEBRTC_IP)")
    cli.add_argument("--signal-port", type=port)
    cli.add_argument("--media-port", type=port)
    cli.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                     help="launch, planner and robot settings (default: repository .env)")
    cli.add_argument("--planner-use-vlm", action="store_true",
                     help="use the same VLM endpoint and credentials for the central planner")
    args = cli.parse_args(argv)
    try:
        values = read_env(args.env_file)
    except (ValueError, OSError) as exc:
        cli.error(str(exc))

    # Resolve only omitted options, so a CLI override also bypasses a bad default.
    def setting(key, convert, fallback=""):
        text = values.get(key, "").strip() or fallback
        if not text:
            return None
        try:
            return convert(text)
        except (ValueError, argparse.ArgumentTypeError):
            cli.error(f"invalid {key} in environment or {args.env_file}")

    if args.seed is None:
        args.seed = setting("BEHAVIOR_SEED", int, "40")
    if not 0 <= args.seed < 2 ** 32:
        cli.error("seed must be in [0, 2**32)")
    if args.variant is None:
        args.variant = setting("BEHAVIOR_VARIANT", str, "default")
    if args.variant not in ("default", "green", "red", "gray"):
        cli.error("invalid BEHAVIOR_VARIANT")
    if args.host is None:
        args.host = setting("BEHAVIOR_HOST", bind_host, "127.0.0.1")
    if args.port is None:
        args.port = setting("BEHAVIOR_PORT", port, "18080")
    if args.gpu is None:
        args.gpu = setting("BEHAVIOR_GPU", int, os.getenv("OMNIGIBSON_GPU_ID") or "1")
    if args.webrtc_ip is None:
        args.webrtc_ip = setting("BEHAVIOR_WEBRTC_IP", stream_address)
    if args.port == args.sim_port:
        cli.error("--port / BEHAVIOR_PORT must differ from --sim-port")
    if args.gpu < 0:
        cli.error("--gpu / BEHAVIOR_GPU must be non-negative")
    return args, values


def launch_summary(args):
    return {"host": args.host, "port": args.port, "webrtc_ip": stream_address(args.webrtc_ip), "gpu": args.gpu}


def load_models(path, *, planner_use_vlm=False):
    """Build both clients from one file without sharing credentials implicitly."""
    return _models_from_values(read_env(path), planner_use_vlm=planner_use_vlm)


def _models_from_values(data, *, planner_use_vlm):
    vlm = AgentConfig.from_values(data)
    options = ModelOptions.from_values(data, "PLANNER")
    if planner_use_vlm:
        if not vlm.configured:
            raise ValueError("--planner-use-vlm requires a configured VLM")
        url, model, key = vlm.base_url, vlm.model, vlm.api_key
    else:
        url = data.get("PLANNER_BASE_URL", "").strip()
        model = data.get("PLANNER_MODEL", "").strip()
        key = data.get("PLANNER_API_KEY", "").strip()
    if not (url and model):
        return vlm, None, ""
    planner = Planner(url, model, key, options=options, timeout=float(data.get("PLANNER_TIMEOUT", "90")),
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
             "--session", str(directory), "--port", str(args.sim_port),
             "--seed", str(args.seed), "--variant", args.variant],
            stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=ROOT,
            env=sim_environment(args, directory), pass_fds=(lock.fileno(),), start_new_session=True)


def configure_http_hosts(app, host):
    """Allow direct access by the configured name or the socket's local address."""
    allowed = {"localhost", "127.0.0.1", host}

    @app.middleware("http")
    async def check_host(request, call_next):
        # With a wildcard bind, Uvicorn reports the actual destination IP per connection.
        server = request.scope.get("server")
        try:
            name = request.url.hostname
        except ValueError:
            name = None
        if not name or (name not in allowed and (not server or name != server[0])):
            return JSONResponse({"detail": "无效的 HTTP Host"}, status_code=400)
        return await call_next(request)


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


async def serve(args, scene, values):
    config, planner, key = _models_from_values(values, planner_use_vlm=args.planner_use_vlm)
    session = None if args.attach else uuid4().hex
    root = args.records.resolve()
    app = create_app(scene, root, planner=planner, config=config, session=session,
                     sim_url=f"http://127.0.0.1:{args.sim_port}", secrets=(key,))
    configure_http_hosts(app, args.host)
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, workers=1,
                                           proxy_headers=False))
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
    args, values = _parse_launch(argv)
    scene = load_scene(args.scene)
    if args.variant != "default" and not any(r["type"] == "turtlebot" for r in scene.robots.values()):
        raise ValueError("非 default 的标识变体需要具备标识观测的场景")
    launch_info = launch_summary(args)
    if args.command == "check":
        options = {role: asdict(ModelOptions.from_values(values, prefix))
                   for role, prefix in (("planner", "PLANNER"), ("agent", "VLM"))}
        print(json.dumps({"scene_id": scene.id, "digest": scene.digest, "objects": list(scene.objects),
                          "robots": list(scene.robots), "profiles": list(scene.profiles),
                          "launch": launch_info, "model_options": options, "seed": args.seed, "variant": args.variant}, ensure_ascii=False))
        return
    print("Launch", json.dumps(launch_info), flush=True)
    asyncio.run(serve(args, scene, values))


if __name__ == "__main__":
    main()
