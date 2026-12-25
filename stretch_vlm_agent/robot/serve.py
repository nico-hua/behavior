"""Serve one interactive Rs_int scene. Only the simulation thread touches Kit."""
import argparse
import json
import math
import os
from pathlib import Path
import random
import signal
import threading
import time
from datetime import datetime, timezone

from api.robot import SkillAPI
from robot.props import INITIAL_TABLES, read_prop_relations
from robot.streaming_config import prepare_streaming, enable_streaming

ROOT = Path(__file__).resolve().parent


def validate_viewer(camera_eye, camera_target, focal_length_mm=12.5):
    def number(value):
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError("Camera values must be finite numbers")
        return float(value)

    def point(value):
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError("Each camera point must contain three coordinates")
        return [number(v) for v in value]

    eye, target, length = point(camera_eye), point(camera_target), number(focal_length_mm)
    if length <= 0 or math.dist(eye, target) < 1e-6 or not math.isfinite(math.dist(eye, target)):
        raise ValueError("Use distinct camera points and a positive focal length")
    return {"camera_eye": eye, "camera_target": target, "focal_length_mm": length}


def frame_camera(sim, camera_eye=None, camera_target=None, focal_length_mm=12.5, *, warmup=True):
    import numpy as np
    import torch
    from scipy.spatial.transform import Rotation

    camera = sim.viewer_camera
    view = validate_viewer(camera_eye if camera_eye is not None else [-.64, .85, 1.62],
                           camera_target if camera_target is not None else [.02, -.26, .47], focal_length_mm)
    eye = np.array(view["camera_eye"])
    forward = np.array(view["camera_target"]) - eye
    forward /= np.linalg.norm(forward)
    # At the zenith the normal world-up reference is parallel to the optical axis.
    right = np.cross(forward, [0., 1., 0.] if abs(forward[2]) > .999999 else [0., 0., 1.])
    right /= np.linalg.norm(right)
    rotation = Rotation.from_matrix(np.column_stack([right, np.cross(right, forward), -forward]))
    camera.focal_length = view["focal_length_mm"]
    camera.set_position_orientation(torch.tensor(eye, dtype=torch.float32),
                                    torch.tensor(rotation.as_quat(), dtype=torch.float32))
    if warmup:
        for _ in range(3):
            sim.render()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=Path, required=True)
    args = parser.parse_args()
    running = threading.Event()
    running.set()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: running.clear())
    api = SkillAPI(host="127.0.0.1", port=18765)
    api.start()
    og = None
    try:
        prepare_streaming()
        import numpy as np
        import torch
        random.seed(40)
        np.random.seed(40)
        torch.manual_seed(40)
        torch.cuda.set_device(int(os.environ["OMNIGIBSON_GPU_ID"]))
        import omnigibson as og
        from omnigibson.macros import gm
        gm.ENABLE_TRANSITION_RULES = False
        gm.USE_GPU_DYNAMICS = False
        gm.ENABLE_OBJECT_STATES = True
        gm.RENDER_VIEWER_CAMERA = True
        from robot.adapter import StretchAdapter, WorkstationEnvironment
        from robot.camera_observation import RobotCameras
        from robot.scene_observation import read_geometry
        from robot.reset_scene import SceneReset
        from robot.executor import RobotSkillExecutor

        env = WorkstationEnvironment(configs=json.loads((ROOT / "scene.json").read_text()))
        adapter = StretchAdapter(env)
        for _ in range(35):
            env.step(adapter.command())
        frame_camera(og.sim)
        stream = enable_streaming()
        cameras = RobotCameras(adapter.robot)
        overview = None
        if overview_file := os.getenv("STRETCH_OVERVIEW_FILE"):
            from robot.overview import OverviewWriter
            overview = OverviewWriter(overview_file)
        initial_scene = SceneReset.capture(env, adapter)
        executor = RobotSkillExecutor(adapter, args.session / "skill_events.jsonl",
                                      max_steps=600, timeout_s=180, cancel_requested=api.action_cancel_requested)
        props = {name: adapter.resolve(name) for name in INITIAL_TABLES}
        bin_obj = adapter.resolve("trash_bin")
        tables = {name: adapter.resolve(name) for name in dict.fromkeys(INITIAL_TABLES.values())}
        idle_steps = 0
        reset_count = 0
        scene_usable = True

        sample_id = 0

        def publish():
            nonlocal sample_id
            if not scene_usable:
                # Retain the last readable snapshot while physics is being recovered.
                api.set_state(ready=False)
                return
            captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            objects, pose = read_geometry(env, adapter)
            images = cameras.capture()
            if overview is not None:
                overview.capture(og.sim.viewer_camera)
            sample_id += 1
            sample = {"sample_id": sample_id, "captured_at": captured_at, "session": args.session.name,
                      "frame": "world"}
            pos, yaw = pose["position_m"], pose["yaw_rad"]
            api.set_state(ready=running.is_set(), objects={**sample, "objects": objects},
                          pose={**sample, **pose}, images=images, state={
                "session": args.session.name, "scene": "Rs_int", "robot": "Stretch",
                "active_phase": adapter.phase, "skill_steps": adapter.step_count,
                "idle_steps": idle_steps, "reset_count": reset_count, "base_xy_yaw": [float(pos[0]), float(pos[1]), float(yaw)],
                "targets": list(adapter.objects), "stream": stream,
            })

        def observed(a):
            if not running.is_set():
                raise RuntimeError("Service stopping")
            if a.step_count % 6 == 0:
                publish()

        adapter.observe_step = observed
        def execute(request):
            def measure():
                objects = {
                    name: {"position_m": obj.get_position_orientation()[0].tolist(),
                           "held": bool(adapter.holding(obj)),
                           **read_prop_relations(obj, tables, bin_obj)}
                    for name, obj in props.items()
                }
                can = objects["can"]
                return {"objects": objects, "can_xyz": can["position_m"], "holding_can": can["held"],
                        "inside_bin": can["inside_trash_bin"], "on_target_table": "brown_table" in can["on_tables"]}
            before = measure()
            result = executor.execute_step(request)
            after = measure()
            entry = {"time": datetime.now(timezone.utc).isoformat(), "skill_id": result["skill_id"],
                     "request": request, "status": result["status"], "before": before, "after": after}
            with (args.session / "physical_checks.jsonl").open("a") as log:
                print(json.dumps(entry), file=log)
            adapter.phase = None
            publish()
            return result

        def reset_scene():
            nonlocal reset_count, scene_usable
            scene_usable = False
            publish()
            entry = {"time": datetime.now(timezone.utc).isoformat(), "pid": os.getpid(),
                     "session": args.session.name}
            try:
                report = initial_scene.restore()
                entry["restoration"] = report
                if not report["success"]:
                    if "error" in report:
                        raise RuntimeError(f"Reset failed at {report['failure_stage']}: {report['error']}")
                    raise RuntimeError("Post-reset checks failed: " + ", ".join(report["failed_checks"]))
                reset_count += 1
                scene_usable = True
                return {"reset_count": reset_count, **entry}
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                entry["reset_count"] = reset_count
                with (args.session / "reset_events.jsonl").open("a") as log:
                    print(json.dumps(entry, allow_nan=False), file=log)
                publish()

        publish()
        print("STRETCH_READY", args.session, json.dumps(stream), flush=True)
        last_update = time.monotonic()
        while running.is_set() and og.app.is_running():
            if api.run_one(execute, reset=reset_scene):
                continue
            started = time.monotonic()
            if scene_usable:
                env.step(adapter.command())  # zero base velocity, retain arm and gripper setpoints
                idle_steps += 1
            else:
                og.sim.render()  # keep the viewer available while awaiting a reset retry
            if started - last_update >= .2:
                publish()
                last_update = started
            time.sleep(max(0., (1 / 30) - (time.monotonic() - started)))
    finally:
        api.close()
        if og is not None and og.app is not None:
            og.shutdown()


if __name__ == "__main__":
    main()
