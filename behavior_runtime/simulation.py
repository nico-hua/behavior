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
from behavior_runtime.skills import validate_arguments
from behavior_runtime.store import write_json
from api.fleet import FleetAPI
from api.robot import _utc
from robot.reset_scene import FleetReset
from robot.scene_observation import robot_pose, world_objects
from robot.serve import frame_camera
from robot.streaming_config import enable_streaming, prepare_streaming
from robot.world import JointSimulation, append_record


def run(scene, directory, api, running, og):
    from robot.adapter import StretchAdapter, WorkstationEnvironment
    from robot.camera_observation import RobotCameras

    controllers = {"stretch": StretchAdapter}
    if any(p["implementation"]["controller"] == "franka" for p in scene.profiles.values()):
        from franka_vlm_agent.robot.adapter import FrankaAdapter

        controllers["franka"] = FrankaAdapter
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
        controller = controllers[profile["implementation"]["controller"]]
        adapters[rid] = controller(env, bodies[rid], scene)
        cameras[rid] = RobotCameras(bodies[rid], profile["cameras"])

    world = JointSimulation(env, adapters, api, directory, lambda: world_objects(scene, objects, adapters),
                            frequency=frequency)
    for _ in range(35):
        world.idle()
    frame_camera(og.sim, **scene.stream)
    update_viewer = partial(frame_camera, og.sim, warmup=False)
    stream = enable_streaming()
    overview = None
    if dest := os.getenv("STRETCH_OVERVIEW_FILE"):
        from robot.overview import OverviewWriter
        overview = OverviewWriter(dest)
    initial = FleetReset(world, scene)
    resets = 0
    usable = True

    def publish():
        captured_at = _utc()
        poses = {rid: {**robot_pose(a.robot), "active_phase": a.phase,
                       "skill_steps": a.step_count} for rid, a in adapters.items()}
        for rid, adapter in adapters.items():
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
        entry = {"session": directory.name, "time": _utc()}
        try:
            result = initial.restore()
            entry["restoration"] = result
            if result["success"]:
                resets += 1
                publish()
                usable = True
            return {**entry, "reset_count": resets, "success": result["success"]}
        except Exception as exc:
            entry["error"] = str(exc)
            raise
        finally:
            append_record(directory / "reset_events.jsonl", {**entry, "reset_count": resets})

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
            if api.run_one(None, reset=reset):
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
    args = parser.parse_args()
    scene = load_scene(args.scene)
    directory = args.session.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    write_json(directory / "resolved_config.json", scene.resolved())
    running = threading.Event()
    running.set()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: running.clear())
    api = FleetAPI(scene, directory.name, args.port, validate=validate_arguments)
    api.start()
    og = None
    try:
        prepare_streaming()
        import numpy as np
        import torch
        random.seed(40)
        np.random.seed(40)
        torch.manual_seed(40)
        torch.cuda.set_device(int(os.getenv("OMNIGIBSON_GPU_ID", "0")))
        import omnigibson as og
        from omnigibson.macros import gm
        gm.ENABLE_TRANSITION_RULES = False
        gm.USE_GPU_DYNAMICS = False
        gm.ENABLE_OBJECT_STATES = True
        gm.RENDER_VIEWER_CAMERA = True
        run(scene, directory, api, running, og)
    finally:
        api.close()
        if og is not None and og.app is not None:
            og.shutdown()


if __name__ == "__main__":
    main()
