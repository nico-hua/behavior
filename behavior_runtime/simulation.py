"""Start one shared OmniGibson world. Only the main thread ever accesses Kit."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from functools import partial
import random
import signal
import threading
import time

from behavior_runtime.config import DEFAULT_SCENE, load_scene
from robot_agent.plugin import load_plugin
from behavior_runtime.store import write_json
from .sim.fleet import FleetAPI
from .sim.robot_api import _utc
from .sim.reset_scene import FleetReset
from .sim.scene_observation import robot_pose, world_objects
from .sim.viewer import frame_camera
from .sim.streaming_config import enable_streaming, prepare_streaming
from .sim.world import JointSimulation, append_record


def seed_simulation(seed):
    import numpy as np
    import torch
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def apply_variant(adapters, variant):
    handlers = [a.set_variant for a in adapters.values() if hasattr(a, "set_variant")]
    if not handlers and variant != "default":
        raise ValueError("The selected scene has no handler for variant " + variant)
    for handler in handlers:
        handler(variant)


def run(scene, directory, api, running, og, *, seed=40, variant="default"):
    from .sim.environment import WorkstationEnvironment
    from .sim.camera_observation import RobotCameras

    config = scene.og_config()
    frequency = config["env"]["action_frequency"]
    env = WorkstationEnvironment(configs=config)
    bodies = {robot.name: robot for robot in env.robots}
    if bodies.keys() != scene.robots.keys():
        raise ValueError(f"Loaded robot names {list(bodies)} differ from the scene")
    objects = {k: env.scene.object_registry("name", k) for k in scene.objects}
    adapters, cameras = {}, {}
    for rid, robot in scene.robots.items():
        profile = scene.profiles[robot["type"]]
        plugin = load_plugin(profile["implementation"]["controller"])
        adapters[rid] = plugin.create_adapter(env, bodies[rid], scene)
        if getattr(adapters[rid], "tray", None) is not None:
            api.mounted[rid] = {adapters[rid].tray.name}
        cameras[rid] = RobotCameras(bodies[rid], profile["cameras"])

    apply_variant(adapters, variant)
    world = JointSimulation(env, adapters, api, directory, lambda: world_objects(scene, objects, adapters),
                            frequency=frequency)
    for _ in range(35):
        world.idle()
    frame_camera(og.sim, **scene.stream)
    update_viewer = partial(frame_camera, og.sim, warmup=False)
    stream = enable_streaming()
    overview = None
    if dest := os.getenv("STRETCH_OVERVIEW_FILE"):
        from .sim.overview import OverviewWriter
        overview = OverviewWriter(dest)
    initial = FleetReset(world, scene)
    resets = 0
    usable = True

    def publish():
        captured_at = _utc()
        poses = {rid: {**robot_pose(a.robot), "active_phase": a.phase,
                       "skill_steps": a.step_count} for rid, a in adapters.items()}
        for rid, adapter in adapters.items():
            if hasattr(adapter, "public_state"):
                poses[rid].update(adapter.public_state())
            if hasattr(adapter, "is_retracted"):
                poses[rid]["retracted"] = bool(adapter.is_retracted())
        images = {rid: camera.capture() for rid, camera in cameras.items()}
        if overview:
            overview.capture(og.sim.viewer_camera)
        api.publish(world.steps, world.measure(), poses, images, stream,
                    captured_at=captured_at, reset_count=resets)

    def reset():
        nonlocal resets, usable
        usable = False
        entry = {"session": directory.name, "time": _utc(), "seed": seed, "variant": variant}
        try:
            seed_simulation(seed)
            result = initial.restore(after_load=partial(apply_variant, adapters, variant))
            entry["restoration"] = result
            if result["success"]:
                resets += 1
                seed_simulation(seed)
                publish()
                usable = True
            return {**entry, "reset_count": resets, "success": result["success"]}
        except Exception as exc:
            entry["error"] = str(exc)
            raise
        finally:
            append_record(directory / "reset_events.jsonl", {**entry, "reset_count": resets})

    seed_simulation(seed)
    publish()
    write_json(directory / "initial_state.json", api.scene_state())
    print("SIMULATION_READY", directory, json.dumps(stream), flush=True)
    parent = int(os.environ.get("BEHAVIOR_CONTROLLER_PID", "0"))
    try:
        while running.is_set() and og.app.is_running():
            if parent and os.getppid() != parent:
                break
            started = time.monotonic()
            api.apply_viewer(update_viewer)
            if api.run_reset(reset):
                continue
            if usable:
                world.tick()
                if world.steps % max(1, round(frequency / 5)) == 0:
                    publish()
            else:
                og.sim.render()
            time.sleep(max(0., 1 / frequency - (time.monotonic() - started)))
    finally:
        world.abort(RuntimeError("Simulation stopped before action completion"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", type=Path, default=DEFAULT_SCENE)
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--seed", type=int, default=40)
    parser.add_argument("--variant", choices=("default", "green", "red", "gray"), default="default")
    args = parser.parse_args()
    if not 0 <= args.seed < 2**32:
        parser.error("--seed must be in [0, 4294967295]")
    scene = load_scene(args.scene)
    directory = args.session.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    write_json(directory / "resolved_config.json", scene.resolved())
    running = threading.Event()
    running.set()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: running.clear())
    api = FleetAPI(scene, directory.name, args.port, seed=args.seed, variant=args.variant)
    api.start()
    og = None
    try:
        prepare_streaming()
        import torch
        seed_simulation(args.seed)
        torch.cuda.set_device(int(os.getenv("OMNIGIBSON_GPU_ID", "0")))
        import omnigibson as og
        from omnigibson.macros import gm
        gm.ENABLE_TRANSITION_RULES = False
        gm.USE_GPU_DYNAMICS = False
        gm.ENABLE_OBJECT_STATES = True
        gm.RENDER_VIEWER_CAMERA = True
        run(scene, directory, api, running, og, seed=args.seed, variant=args.variant)
    except Exception:
        # Isaac Sim can terminate the interpreter in shutdown() before Python
        # prints the uncaught exception. Preserve the cause in console.log.
        import traceback
        traceback.print_exc()
        raise
    finally:
        api.close()
        if og is not None and og.app is not None:
            og.shutdown()


if __name__ == "__main__":
    main()
