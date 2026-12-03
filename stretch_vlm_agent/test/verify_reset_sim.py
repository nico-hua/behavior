"""Real-physics reset regression. Run in its own headless process with the demo GPU lock."""
import argparse
import json
import math
import os
from pathlib import Path
import sys
import traceback
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1] / "robot"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    report = {"pid": os.getpid(), "cases": []}
    passed = False
    og = api = None
    try:
        os.environ["OMNIGIBSON_HEADLESS"] = "1"
        import torch
        torch.manual_seed(40)
        torch.cuda.set_device(int(os.environ["OMNIGIBSON_GPU_ID"]))
        import omnigibson as og
        from omnigibson.macros import gm
        gm.ENABLE_TRANSITION_RULES = False
        gm.ENABLE_OBJECT_STATES = True
        gm.USE_GPU_DYNAMICS = False
        gm.RENDER_VIEWER_CAMERA = False
        from robot.adapter import WorkstationEnvironment, StretchAdapter
        from robot.executor import RobotSkillExecutor
        from omnigibson.object_states import OnTop
        env = WorkstationEnvironment(configs=json.loads((ROOT/"scene.json").read_text()))
        a = StretchAdapter(env)
        for _ in range(35):
            env.step(a.command())
        # Import after Kit startup, as in the service. Development can run pure CPU checks independently.
        from robot.reset_scene import SceneReset
        from api.robot import SkillAPI
        scene_reset = SceneReset.capture(env, a)
        can, table = a.resolve("can"), a.resolve("blue_table")

        fixtures = {name: a.resolve(name) for name in ("blue_table", "brown_table", "trash_bin")}

        def fixture_positions():
            return {name: obj.get_position_orientation()[0].tolist() for name, obj in fixtures.items()}

        def measure():
            pos, q = a.robot.get_position_orientation()
            return {"fixture_positions": fixture_positions(), "robot_xyz": pos.tolist(), "upright_z": 1 - 2 * (float(q[0])**2 + float(q[1])**2),
                    "can_xyz": can.get_position_orientation()[0].tolist(),
                    "on_source_table": bool(can.states[OnTop].get_value(table)),
                    "holding_can": bool(a.holding(can)),
                    "fingers": a.robot.get_joint_positions()[a.finger_idx].tolist()}

        baseline = report["baseline"] = measure()
        assert baseline["upright_z"] > .99 and baseline["on_source_table"] and not baseline["holding_can"]
        api = SkillAPI(port=0)
        api.start()
        api.set_state(ready=True, state={})
        url = f"http://127.0.0.1:{api.port}"
        executor = RobotSkillExecutor(a, out/"skill_events.jsonl", max_steps=600, timeout_s=180)

        def post_and_run(path, payload=None):
            req = Request(url + path, data=b"" if payload is None else json.dumps(payload).encode(),
                          method="POST", headers={"Content-Type":"application/json"})
            with urlopen(req, timeout=5) as resp:
                assert resp.status == 202, resp.status
                action_id = json.load(resp)["id"]
            assert api.run_one(executor.execute_step, reset=scene_reset.restore)
            with urlopen(url+"/actions/"+action_id, timeout=5) as resp:
                return json.load(resp)

        def verify_case(name):
            case = {"case": name, "before": measure()}
            report["cases"].append(case)
            op = post_and_run("/reset")
            case.update(operation=op, after=measure())
            assert op["status"] == "succeeded" and op["result"]["success"], op
            after = case["after"]
            assert after["upright_z"] > .99 and not after["holding_can"] and after["on_source_table"], after
            for name, xyz in baseline["fixture_positions"].items():
                assert math.dist(after["fixture_positions"][name], xyz) < .002, name
            assert math.dist(after["robot_xyz"], baseline["robot_xyz"]) < .02
            assert math.dist(after["can_xyz"], baseline["can_xyz"]) < .02
            assert max(abs(x-y) for x,y in zip(after["fingers"],baseline["fingers"])) < .035
            print("PASS", name, case["before"], after, flush=True)

        # Fault fixture only. Set an overturned base and a can on the floor, then advance real physics.
        def vec(v):
            return torch.tensor(v, dtype=torch.float32)
        a.robot.set_position_orientation(vec([-.85,.4,.3]),vec([0.,.70710678,0.,.70710678]))
        can.set_position_orientation(vec([.28,.32,.07]),vec([0.,.70710678,0.,.70710678]))
        for _ in range(30):
            env.step(a.command())
        fallen = measure()
        report["fault_fixture"] = fallen
        assert abs(fallen["upright_z"]) < .65 and fallen["can_xyz"][2]<.2 and not fallen["on_source_table"],fallen
        # Displace all three fixed fixtures via the simulator API before the same reset.
        for obj in fixtures.values():
            pos, quat = obj.get_position_orientation()
            obj.set_position_orientation(pos + vec([.10, .05, 0.]), quat)
        for name, xyz in fixture_positions().items():
            assert math.dist(xyz, baseline["fixture_positions"][name]) > .09, name
        verify_case("fallen_robot_ground_can_and_displaced_fixtures")
        for action in ({"skill":"navigate","target":"blue_table"}, {"skill":"pick","target":"can"}):
            row = post_and_run("/actions", action)
            assert row["status"]=="succeeded", (action,row)
        assert measure()["holding_can"]
        verify_case("active_sticky_grasp")
        verify_case("already_at_baseline")
        passed = True
    except Exception:
        report["exception"] = traceback.format_exc()
        print(report["exception"], flush=True)
    finally:
        report["passed"] = passed
        (out/"results.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
        if api:
            api.close()
        if og is not None and og.app is not None:
            og.shutdown()
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
