"""Submit or audit a real multi-robot run. Only --submit starts a new task.

python -B -m tests.verify_cooperation --scene dual_buffer_swap --submit --video
python -B -m tests.verify_cooperation RUN_ID --offline --records records
"""
import argparse
from contextlib import nullcontext
import json
import math
from pathlib import Path
import re
import shutil
import sys

import httpx

from behavior_runtime import ROOT
from behavior_runtime.config import Layout, SceneCatalog, load_scene
from behavior_runtime.coordination import ReleaseCheck, validate_checkpoints
from behavior_runtime.placement import validate_placements
from central_planner.models import Plan
from tests.verify_handoff import poll, read, recording, records, require


INSTRUCTIONS = {
    "dual_buffer_swap": "请交换蓝桌上的易拉罐和棕桌上的水瓶，完成后两个中转台都要清空。",
    "inspection_delivery": "先看会议室门口的标识牌。绿色就送水，红色就停止配送并告诉我。看不清时也不要进入。",
    "kitchen_preparation": "从储物柜取出牛奶，把牛奶和工作台上的矿泉水一起放到早餐桌，最后关好柜门。",
    "warehouse_transport": "将高架上的商品运到出货区的绿色工作台，卸货后让运输机器人返回装货站。",
    "collaborative_packing": "收集高架上的饮用水和工作台上的饼干盒、易拉罐，将它们装入蓝色周转箱，再把整箱搬到出货台。",
}


def watch(client, args):
    uid = args.task_id
    video = nullcontext()
    if args.submit:
        health = client.get("/health").raise_for_status().json()
        require(health["ready"] and not health["busy"] and health["scene_id"] == args.scene, health)
        scene = load_scene(ROOT / "configs/scenes" / f"{args.scene}.yaml")
        state = client.get("/scene").raise_for_status().json()
        objects = {o["id"]: o for o in state["objects"]}
        for name in scene.by_role("graspable"):
            relations = scene.objects[name]["initial_relations"]
            require(objects[name]["held_by"] is None and all(t in objects[name][r] for r, t in relations.items()),
                    f"{name} 不在初始位置，请检查是否需要重置。未提交任务。")
        if args.video:
            require(shutil.which("ffmpeg") and
                    (args.records / "sessions" / health["session"] / "overview.jpg").is_file(),
                    "录像需要 ffmpeg 及当前会话的 overview.jpg")
        uid = client.post("/tasks", json={"task": INSTRUCTIONS[args.scene]}).raise_for_status().json()["id"]
        if args.video:
            video = recording(args.records, health["session"], uid)
    print(f"run_id={uid}", file=sys.stderr, flush=True)
    with video as capture:
        try:
            return poll(client, uid, args.timeout, capture)
        except ValueError:
            # A red or unreadable sign deliberately fails the inspection node.
            run = client.get(f"/tasks/{uid}").raise_for_status().json()
            if run["scene_id"] == "inspection_delivery" and run["status"] == "failed":
                return run
            raise


def swap_metrics(initial, frames):
    """Hold the last pose between archived actions; process simultaneous samples together."""
    poses = {rid: r["position_m"][:2] for rid, r in initial["robots"].items()}
    samples = {}
    for f in frames:
        samples.setdefault(f["tick"], {})[f["robot_id"]] = f["position_m"][:2]
    minimum = math.inf
    for tick in sorted(samples):
        poses.update(samples[tick])
        minimum = min(minimum, math.dist(poses["robot_1"], poses["robot_2"]))
    return {"min_distance_m": minimum, "brake_count": sum(f.get("safety_stop") == "robot_proximity" for f in frames)}


def inspect(messages, actions, refused):
    feedback = {}
    for message in records(messages):
        if message["role"] == "tool":
            data = json.loads(message["content"])
            if data.get("action_id"):
                feedback[data["action_id"]] = data.get("feedback", {})
    sampled = feedback[actions["inspect_sign"]]
    parked = feedback[actions["return_home"]]
    reading = sampled["reading"]
    require(sampled["sign"] == "access_sign" and sampled["sample_step"] is not None
            and parked["sample_step"] == sampled["sample_step"] and parked["reading"] == reading
            and parked["parked"] is True, "缺少同一次巡检的读牌和停车证据")
    require(reading in (("red", "unknown") if refused else ("green",)), "标识与配送结果不符")
    return {"reading": reading, "sample_step": sampled["sample_step"], "parked": True}


def has_evidence(aid, tool, checks, seen, skills):
    check = checks.get(aid)
    if not check or check["request"]["skill"] != tool:
        return False
    # A synchronous sensor query can return without a simulation step.
    # Still require a successful physical check with the same action ID.
    return aid in seen or (skills[tool].get("read_only") is True
                           and check["before"]["tick"] == check["after"]["tick"])


def verify_placement(event, placement, checks, scene):
    require(event["success"] and event["placement"] == placement, "放置校验失败或目标不一致")
    action = checks[event["placement_action_id"]]
    request = action["request"]
    require(request["skill"] in ("place_on", "place_container") and placement.items() <= request.items(),
            "放置技能与计划不符")
    samples = event["samples"]
    ticks = [s["tick"] for s in samples]
    require(len(ticks) >= 3 and ticks == sorted(set(ticks)) and ticks[0] > action["after"]["tick"], "放置时序错误")
    target = placement["target"]
    radius = scene.objects[target].get("placement_radius_m", math.inf)
    tilt = scene.objects[placement["object"]].get("max_tilt_deg", math.inf)
    for s in samples:
        require(target in s["on"] and s["held_by"] is None and s["tilt_deg"] <= tilt and s["offset_m"] <= radius
                and math.dist(s["center_m"], samples[0]["center_m"]) <= .005
                and s["speed_m_s"] <= .02 and s["spin_rad_s"] <= .3, f"{target} 放置不稳定或超过限制")
    return ticks[-1]


def verify(root, uid, api_run=None):
    require(re.fullmatch(r"[0-9a-f]{32}", uid), "请使用顶层任务 ID")
    folder = root / "runs" / uid
    run = read(folder / "result.json")
    require(run["id"] == uid and (api_run is None or api_run == run), "运行记录与任务不匹配")
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", run["session"]), "会话 ID 无效")
    name = run["scene_id"]
    refused = name == "inspection_delivery" and run["status"] == "failed"
    require(name in INSTRUCTIONS and (run["status"] == "succeeded" or refused), run.get("error") or run["status"])
    config = read(folder / "resolved_config.json")
    scene = SceneCatalog(Layout.model_validate(config["layout"]), config["profiles"])
    initial = read(folder / "scene_snapshot.json")
    require(scene.id == name and scene.checkpoints and initial["session"] == run["session"], "场景归档不匹配")
    require(read(folder / "planning" / "dag.json") == run["plan"], "计划归档不一致")
    plan = Plan.model_validate(run["plan"])
    validate_checkpoints(scene, plan)
    validate_placements(scene, plan, initial)
    history = list(records(folder / "events.jsonl"))
    report = {"id": uid, "scene_id": name, "status": run["status"], "stages": {}}
    frames, ends, starts = [], {}, {}
    final = {"tick": -1}
    require(set(run["tasks"]) == {node.id for node in plan.tasks}, "节点与执行记录不匹配")
    for node in plan.tasks:
        key, rid = node.id, node.robot_id
        row = run["tasks"][key]
        tid = row["task_id"]
        require(row["robot_id"] == rid and re.fullmatch(r"[0-9a-f]{32}", tid), f"{key} 任务 ID 不匹配")
        ctx = dict(run_id=uid, session=run["session"], node_id=key, task_id=tid, robot_id=rid)
        sim = root / "sessions" / run["session"] / "tasks" / tid
        events = [e for e in history if e.get("node_id") == key]
        require(all((e["run_id"], e["task_id"], e["robot_id"]) == (uid, tid, rid) for e in events),
                f"{key} 事件关联错误")
        goal = node.placement.model_dump() if node.placement else None
        release = ReleaseCheck(scene, dict(ctx, placement=goal))
        stage = release.stage
        if refused and stage == "deliver":
            require(row["status"] == "skipped" and not row["started_at"] and not any(sim.glob("*.jsonl"))
                    and not any(e.get("action_id") for e in events), "拒送后仍派发了配送动作")
            report["stages"][stage] = {"status": "skipped"}
            continue
        require(row["status"] == ("failed" if refused else "succeeded"), f"{key} 未按预期结束")
        checks = {}
        for check in records(sim / "physical_checks.jsonl"):
            require(ctx.items() <= check.items(), f"{key} 技能归档关联错误")
            if check["status"] == "SKILL_SUCCEEDED":
                checks[check["action_id"]] = check
            if check["after"]["tick"] > final["tick"]:
                final = check["after"]
        trace = list(records(sim / "trajectory.jsonl"))
        require(trace and all(ctx.items() <= f.items() for f in trace), f"{key} 缺少动作轨迹")
        require(all(a["tick"] < b["tick"] for a, b in zip(trace, trace[1:])), f"{key} 轨迹时序错误")
        seen = {f["action_id"] for f in trace}
        skills = scene.profiles[scene.robots[rid]["type"]]["skills"]
        actions = {}
        for e in events:
            if e["event"] == "tool_result" and e.get("status") == "succeeded" and e.get("action_id"):
                aid = e["action_id"]
                require(has_evidence(aid, e["tool"], checks, seen, skills),
                        f"{key} 缺少技能证据 {e['tool']} ({aid})")
                actions[e["tool"]] = aid
                release.observe(e)
        starts[key], ends[key] = trace[0]["tick"], trace[-1]["tick"]
        if name == "dual_buffer_swap":
            frames.extend(trace)
        if stage == "inspect":
            report.update(inspect(folder / "tasks" / tid / "messages.jsonl", actions, refused))
        if refused:
            sequence = iter(release.actions)
            require(all(a in sequence for a in release.rule.actions) and row["failure_reason"], "缺少拒送依据")
        else:
            event, = [e for e in events if e["event"] == "release_check"]
            require(event["success"] and event["checkpoint"] == stage, f"{key} 未通过放行检查")
            after = next(reversed(checks.values()))["after"]
            release.check({"ready": True, "session": run["session"], "robots": {rid: event["robot"]},
                           "objects": list(after["objects"].values())})
            ends[key] = max(ends[key], event["tick"])
            if goal:
                placement, = [e for e in events if e["event"] == "placement_check"]
                ends[key] = max(ends[key], verify_placement(placement, goal, checks, scene))
        report["stages"][stage] = {"robot": rid, "actions": release.actions, "ticks": [starts[key], ends[key]]}
        if stage == "transport":
            cargo = [f for f in trace if f["skill"] == "transport"]
            require(cargo and all(f["cargo"] == ["water_bottle"] and f["tilt_deg"] <= 12
                                  and f["offset_m"] <= .045 for f in cargo), "运输途中货物异常")
            report["max_offset_m"] = max(f["offset_m"] for f in cargo)
        if stage == "ship":
            carried = [f for f in trace if f["skill"] == "carry_container"]
            require(carried and all(f["holding_both"] and set(f["packed"]) == set(release.rule.inside)
                                    for f in carried), "搬运期间单侧失握或货物掉落")
    for node in plan.tasks:
        if node.id in starts:
            for parent in node.depends_on:
                require(ends[parent] < starts[node.id]
                        and run["tasks"][parent]["ended_at"] <= run["tasks"][node.id]["started_at"],
                        f"{node.id} 早于前置节点 {parent} 验收")
    if frames:
        report.update(swap_metrics(initial, frames))
    goals = {
        "dual_buffer_swap": {"water_bottle": "blue_table", "can": "brown_table"},
        "inspection_delivery": {"water_bottle": "supply_table" if refused else "meeting_table"},
        "kitchen_preparation": {"milk_carton": "breakfast_milk", "water_bottle": "breakfast_water"},
        "warehouse_transport": {"water_bottle": "shipping_table"},
        "collaborative_packing": {"blue_tote": "shipping_table"},
    }[name]
    items = final["objects"]
    for key, target in goals.items():
        require(items[key]["on"] == [target] and items[key]["held_by"] is None, f"{key} 未放稳在 {target}")
    if name == "collaborative_packing":
        for key in ("water_bottle", "cookie_box", "can"):
            require("blue_tote" in items[key]["inside"] and items[key]["held_by"] is None, f"{key} 未装入箱")
    return {**report, "verified": True, "outcome": "refused" if refused else "completed", "on": goals}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", nargs="?")
    parser.add_argument("--scene", choices=INSTRUCTIONS)
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--records", type=Path, default=ROOT / "records")
    parser.add_argument("--api", default="http://127.0.0.1:18080")
    parser.add_argument("--timeout", type=float, default=1800)
    args = parser.parse_args()
    if args.submit:
        if not args.scene or args.task_id or args.offline:
            parser.error("新任务请指定 --scene SCENE --submit [--video]")
    elif args.scene or args.video or not re.fullmatch(r"[0-9a-f]{32}", args.task_id or ""):
        parser.error("核验已有记录请指定 RUN_ID [--offline]")
    run = None
    if not args.offline:
        with httpx.Client(base_url=args.api, timeout=15, trust_env=False) as client:
            run = watch(client, args)
    print(json.dumps(verify(args.records, args.task_id or run["id"], run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError, StopIteration) as exc:
        sys.exit(f"验收失败 {exc}")
