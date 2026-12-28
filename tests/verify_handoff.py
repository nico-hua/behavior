"""Verify a real high-shelf transfer or hotel turnover. Only --submit starts a new task.

python -B -m tests.verify_handoff --submit
python -B -m tests.verify_handoff --scene hotel_turnover --submit
python -B -m tests.verify_handoff RUN_ID
python -B -m tests.verify_handoff RUN_ID --offline --records records
"""
import argparse
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager

import httpx


INSTRUCTION = "请把高架上的水瓶送到客厅的绿色目标桌上，保持水瓶直立。"
HOTEL_INSTRUCTION = "请清走客厅绿色桌上的易拉罐，送到回收台。再把高架上的新水瓶直立放在绿色桌中央。"
ITEM = "water_bottle"
ROUTE = [("franka_1", "high_shelf", "handoff_table"), ("stretch_1", "handoff_table", "destination_table")]


def require(condition, message):
    if not condition:
        raise ValueError(str(message))


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def records(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


@contextmanager
def recording(root, session, uid):
    """Encode the simulator's atomic overview snapshots, once per new frame."""
    if not re.fullmatch(r"[0-9a-f]{32}", uid) or not re.fullmatch(r"[a-zA-Z0-9_-]+", session):
        raise ValueError("Invalid run or session ID")
    src = root / "sessions" / session / "overview.jpg"
    dest = root / "runs" / uid / "overview.mp4"
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-n", "-f", "image2pipe",
           "-framerate", "6", "-vcodec", "mjpeg", "-i", "pipe:0",
           "-an", "-c:v", "libx264", "-threads", "2", "-pix_fmt", "yuv420p",
           "-crf", "18", "-movflags", "+faststart", str(dest)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
        last = None

        def capture():
            nonlocal last
            if src.is_file() and (stamp := src.stat().st_mtime_ns) != last:
                encoder.stdin.write(src.read_bytes())
                last = stamp

        try:
            yield capture
        finally:
            encoder.stdin.close()
            if encoder.wait():
                print(f"视频编码失败，请检查 {dest}", file=sys.stderr)


def watch(client, uid, timeout, video_root=None, scene="high_shelf_transfer"):
    if not uid:
        health = client.get("/health").raise_for_status().json()
        require(health["ready"] and health["scene_id"] == scene, health)
        state = client.get("/scene").raise_for_status().json()
        item = next((o for o in state["objects"] if o["id"] == ITEM), None)
        require(item and "high_shelf" in item["on"] and item["held_by"] is None,
                "水瓶不在高架，未提交任务。请先确认是否需要重置场景。")
        instruction = INSTRUCTION
        if scene == "hotel_turnover":
            can = next((o for o in state["objects"] if o["id"] == "can"), None)
            require(can and "destination_table" in can["on"] and can["held_by"] is None,
                    "易拉罐不在绿色桌上，未提交任务。请先确认是否需要重置场景。")
            instruction = HOTEL_INSTRUCTION
        if video_root:
            require(shutil.which("ffmpeg") and (video_root / "sessions" / health["session"] / "overview.jpg").is_file(),
                    "录像需要 ffmpeg 及当前会话的 overview.jpg")
        uid = client.post("/tasks", json={"task": instruction}).raise_for_status().json()["id"]
    print(f"run_id={uid}", file=sys.stderr, flush=True)
    if video_root:
        with recording(video_root, health["session"], uid) as capture:
            return poll(client, uid, timeout, capture)
    return poll(client, uid, timeout)


def poll(client, uid, timeout, capture=None):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        run = client.get(f"/tasks/{uid}").raise_for_status().json()
        require(run["id"] == uid, "API 返回了其他任务")
        if run["status"] not in ("planning", "running", "cancelling"):
            require(run["status"] == "succeeded", run.get("error") or run["status"])
            return run
        status = (run["status"], {k: v["status"] for k, v in run["tasks"].items()})
        if status != last:
            print(*status, file=sys.stderr, flush=True)
            last = status
        require(time.monotonic() < deadline, f"等待超时，未取消任务。可继续核验 {uid}")
        if capture:
            for _ in range(10):
                capture()
                time.sleep(.1)
        else:
            time.sleep(1)


def verify_segment(root, run, event, route, objects, item=ITEM):
    rid, source, target = route
    key, tid = event["node_id"], event["task_id"]
    require(re.fullmatch(r"[0-9a-f]{32}", tid), f"无效节点任务 ID {tid}")
    row = run["tasks"][key]
    require(row["status"] == "succeeded" and row["robot_id"] == rid and row["task_id"] == tid,
            f"{key} 的机器人或任务状态不匹配")
    folder = root / "runs" / run["id"] / "tasks" / tid
    sim = root / "sessions" / run["session"] / "tasks" / tid
    require(read(folder / "result.json") == row, f"{key} 的结果归档不匹配")
    require((folder / "messages.jsonl").stat().st_size and any((folder / "images").glob("*-wrist.jpg")),
            f"{key} 缺少 Agent 消息记录或腕部图像")
    require(event["success"] and event["placement"] == {"object": item, "target": target}, event)
    samples = event["samples"]
    ticks = [s["tick"] for s in samples]
    require(len(ticks) >= 3 and ticks == sorted(set(ticks)), f"{key} 缺少递增的仿真采样")
    for sample in samples:
        require(target in sample["on"] and sample["held_by"] is None, sample)
        if item == ITEM or "max_tilt_deg" in objects[item]:
            require(sample["tilt_deg"] <= objects[item]["max_tilt_deg"], sample)
        if "placement_radius_m" in objects[target]:
            require(sample["offset_m"] <= objects[target]["placement_radius_m"], sample)
        if rid == "franka_1":
            require(sample["retracted"] is True, "机械臂没有撤离交接区")
        require(math.dist(sample["center_m"], samples[0]["center_m"]) <= .005
                and sample["speed_m_s"] <= .02 and sample["spin_rad_s"] <= .3, sample)

    expected = dict(run_id=run["id"], session=run["session"], task_id=tid, node_id=key, robot_id=rid)
    pickup = drop = navigation = None
    for check in records(sim / "physical_checks.jsonl"):
        require(expected.items() <= check.items(), f"{key} 物理记录关联 ID 错误")
        if check["status"] != "SKILL_SUCCEEDED":
            continue
        command = check["request"]
        before, after = (check[stage]["objects"][item] for stage in ("before", "after"))
        if command["skill"] == "pick" and command["target"] == item:
            require(source in before["on"] and after["held_by"] == rid, f"{key} 未从 {source} 拿起{item}")
            pickup = check["action_id"]
        elif command["skill"] == "navigate" and command["target"] == target and pickup:
            require(before["held_by"] == after["held_by"] == rid, f"运输时丢失{item}")
            navigation = check["action_id"]
        elif check["action_id"] == event["placement_action_id"]:
            require(pickup and command["skill"] == "place_on" and command["object"] == item
                    and command["target"] == target and before["held_by"] == rid and after["held_by"] is None,
                    f"{key} 未完成匹配的放置")
            drop = check["action_id"]
    require(pickup and drop and (rid != "stretch_1" or navigation), f"{key} 缺少取放或运输动作")
    seen, first, last, count = set(), None, -1, 0
    for frame in records(sim / "trajectory.jsonl"):
        require(expected.items() <= frame.items() and frame["tick"] > last, f"{key} 轨迹 ID 或时序错误")
        if first is None:
            first = frame["tick"]
        last = frame["tick"]
        seen.add(frame["action_id"])
        count += 1
    require({pickup, drop, navigation} - {None} <= seen and last < ticks[0], f"{key} 动作轨迹缺失或时序错误")
    return {"node_id": key, "task_id": tid, "robot": rid, "from": source, "to": target,
            "trajectory_ticks": [first, last], "frames": count, "check_ticks": ticks,
            "object": item, "offset_m": samples[-1]["offset_m"],
            "tilt_deg": samples[-1]["tilt_deg"], "center_m": samples[-1]["center_m"]}


def verify(root, uid, api_run=None):
    require(re.fullmatch(r"[0-9a-f]{32}", uid), "请指定 POST /tasks 返回的顶层任务 ID")
    folder = root / "runs" / uid
    run = read(folder / "result.json")
    require(api_run is None or api_run == run, "任务 API 与归档结果不一致")
    require(run["id"] == uid and run["status"] == "succeeded"
            and run["scene_id"] in ("high_shelf_transfer", "hotel_turnover"),
            run.get("error") or "场景不匹配或任务未成功")
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", run["session"]), "仿真会话 ID 错误")
    plan = read(folder / "planning" / "dag.json")
    require(plan == run["plan"], "规划归档与结果不一致")
    objects = {o["id"]: o for o in read(folder / "resolved_config.json")["layout"]["objects"]}
    history = list(records(folder / "events.jsonl"))
    checks = [e for e in history if e["event"] == "placement_check" and e["placement"]["object"] == ITEM]
    require(len(checks) == 2, "未找到水瓶交接和送达两次放置校验")
    nodes = {n["id"]: n for n in plan["tasks"]}
    first, second = (event["node_id"] for event in checks)
    require(first in nodes[second]["depends_on"], "第二次搬运未依赖第一次放置")
    cleanup = []
    if run["scene_id"] == "hotel_turnover":
        cleanup = [e for e in history if e["event"] == "placement_check" and e["placement"]["object"] == "can"]
        require(len(cleanup) == 1 and len(nodes) == 3, "预期清桌、备水、送水三个搬运节点")
        clear = cleanup[0]["node_id"]
        require(not nodes[clear]["depends_on"] and not nodes[first]["depends_on"]
                and set(nodes[second]["depends_on"]) == {clear, first}, "送水必须等待并行的清桌和备水")
        a, b, delivery = (run["tasks"][k] for k in (clear, first, second))
        require(max(a["started_at"], b["started_at"]) < min(a["ended_at"], b["ended_at"]),
                "清桌与备水没有并行执行")
        require(delivery["started_at"] >= max(a["ended_at"], b["ended_at"]), "送水启动过早")
    for event in checks + cleanup:
        node = nodes[event["node_id"]]
        require(node.get("placement", event["placement"]) == event["placement"]
                and node["robot_id"] == event["robot_id"] and uid == event["run_id"], event)
        reports = [e for e in history if e["event"] == "task_report" and e["task_id"] == event["task_id"]]
        require(len(reports) == 1 and reports[0]["arguments"]["success"]
                and reports[0]["arguments"]["task_id"] == event["task_id"], "缺失有效的 Agent 上报")
    preparation, delivery = [verify_segment(root, run, e, route, objects) for e, route in zip(checks, ROUTE)]
    start = delivery["trajectory_ticks"][0]
    require(preparation["check_ticks"][-1] < start, "交接校验前已开始接取")
    segments = [preparation, delivery]
    if cleanup:
        clearing = verify_segment(root, run, cleanup[0], ("stretch_1", "destination_table", "return_table"),
                                  objects, item="can")
        require(clearing["check_ticks"][-1] < start, "清桌验收前已开始接取")
        path = root / "sessions" / run["session"] / "tasks" / delivery["task_id"] / "physical_checks.jsonl"
        final = list(records(path))[-1]["after"]["objects"]
        for item, target in (("can", "return_table"), (ITEM, "destination_table")):
            require(final[item]["on"] == [target] and final[item]["held_by"] is None,
                    f"{item} 最终未稳放在 {target} 或仍被夹持")
        segments.insert(0, clearing)
    return {"verified": True, "id": uid, "session": run["session"], "segments": segments}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", nargs="?", help="顶层任务 ID，仅查询和验证")
    parser.add_argument("--scene", choices=("high_shelf_transfer", "hotel_turnover"),
                        help="提交时选择场景，默认 high_shelf_transfer。已有记录按场景自动验收。")
    parser.add_argument("--submit", action="store_true", help="提交一条真实搬运指令并验收")
    parser.add_argument("--video", action="store_true", help="与 --submit 一起使用，保存 6 fps 的仿真全景录像")
    parser.add_argument("--offline", action="store_true", help="仅检查磁盘归档")
    parser.add_argument("--api", default="http://127.0.0.1:18080")
    parser.add_argument("--records", type=Path, default=Path(__file__).resolve().parents[1] / "records")
    parser.add_argument("--timeout", type=float, default=1200)
    args = parser.parse_args()
    if args.scene and not args.submit:
        parser.error("--scene 仅与 --submit 一起使用")
    if bool(args.task_id) == args.submit or (args.submit and args.offline) or (args.video and not args.submit):
        parser.error("必须提供任务 ID，或单独使用 --submit 启动新任务")
    if args.task_id and not re.fullmatch(r"[0-9a-f]{32}", args.task_id):
        parser.error("请指定 POST /tasks 返回的顶层任务 ID")
    api_run = None
    if not args.offline:
        with httpx.Client(base_url=args.api, timeout=10, trust_env=False) as client:
            api_run = watch(client, args.task_id, args.timeout, args.records if args.video else None,
                            args.scene or "high_shelf_transfer")
    result = verify(args.records, args.task_id or api_run["id"], api_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, httpx.HTTPError, KeyError, TypeError) as exc:
        sys.exit(f"验收失败 {exc}")
