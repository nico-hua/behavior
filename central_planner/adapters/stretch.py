"""Stretch's public task API and optional, read-only access to its physical checks."""
import asyncio
import json
import re
from pathlib import Path

import httpx

from . import Busy, Rejected
from ..models import LocalResult, Node, ObjectInfo, Robot, RobotState, Scene, Verification


def summarize(snapshot: dict) -> Scene:
    """Use collision boxes only for approximate context, ignoring decorative geometry."""
    objects, boxes = {}, {}
    for raw in snapshot["objects"]:
        if raw.get("skill_target") is not True:
            continue
        key = raw["id"]
        if key in objects:
            raise ValueError(f"重复场景物体 {key}")
        objects[key] = ObjectInfo(category=raw["category"], position_m=raw["position_m"],
                                  color=raw.get("color"), state={"skill_target": True})
        if raw.get("aabb_m"):
            boxes[key] = raw["aabb_m"]
    for key, box in boxes.items():
        obj = objects[key]
        for target, container in boxes.items():
            if key == target:
                continue
            low, high = container["min"], container["max"]
            if not all(low[i] <= obj.position_m[i] <= high[i] for i in (0, 1)):
                continue
            category = objects[target].category
            if category == "table" and abs(box["min"][2] - high[2]) <= .025:
                obj.estimated_relations.setdefault("on", []).append(target)
            elif category == "trash_can" and low[2] <= obj.position_m[2] <= high[2]:
                obj.estimated_relations.setdefault("inside", []).append(target)
    return Scene(session=snapshot["session"], objects=objects)


def _after(log: Path, session: str, action_id: str, subject: str) -> dict:
    if not log.is_file():
        return {}
    with log.open(encoding="utf-8") as lines:
        for line in lines:
            entry = json.loads(line)
            action = entry["action"]
            if entry["session"] != session or action.get("id") != action_id:
                continue
            skill = (action.get("result") or {}).get("skill_id")
            for check in entry["physical_checks"]:
                if skill and check.get("skill_id") == skill:
                    return check["after"]["objects"].get(subject, {})
    return {}


class StretchAdapter:
    def __init__(self, robot: Robot, client: httpx.AsyncClient):
        self.url = robot.url.rstrip("/")
        self.client = client
        self.evidence = Path(robot.evidence_dir) if robot.evidence_dir else None

    async def _get(self, path):
        response = await self.client.get(self.url + path)
        response.raise_for_status()
        return response.json()

    async def scene(self) -> Scene:
        return summarize(await self._get("/scene/objects"))

    async def state(self) -> RobotState:
        sim, agent, pose = await asyncio.gather(
            self._get("/status"), self._get("/agent/health"), self._get("/robot/pose"))
        session = sim["state"]["session"]
        ready = (sim["ready"] is True and pose["session"] == session
                 and agent["ok"] is True and agent["configured"] is True)
        return RobotState(online=ready, busy=sim["busy"] or agent["busy"], session=session,
                          position_m=pose["position_m"], yaw_rad=pose["yaw_rad"],
                          reason=None if ready else "仿真未就绪、会话变化或 Agent 未配置")

    async def submit(self, node: Node) -> str:
        response = await self.client.post(self.url + "/tasks", json={"task": node.description})
        if response.status_code == 409:
            raise Busy()
        if response.status_code in (400, 403, 404, 413, 415, 503):
            raise Rejected(f"本地 Agent 拒绝任务 HTTP {response.status_code} {response.text[:256]}")
        response.raise_for_status()
        local_id = response.json().get("id")
        if response.status_code != 202 or not isinstance(local_id, str) or not re.fullmatch("[0-9a-f]{32}", local_id):
            raise ValueError("本地任务受理回执无效")
        return local_id

    async def poll(self, local_id: str) -> LocalResult:
        # Retry reads of an acknowledged ID only, under the scheduler's deadline.
        for attempt in range(3):
            try:
                row = await self._get("/tasks/" + local_id)
                break
            except httpx.HTTPStatusError as exc:
                if attempt == 2 or exc.response.status_code not in (429, 500, 502, 503, 504):
                    raise
            except httpx.TransportError:
                if attempt == 2:
                    raise
            await asyncio.sleep(.25 * (attempt + 1))
        if row.get("id") != local_id:
            raise ValueError("本地任务 ID 不匹配")
        # A restart or lost action result can leave the simulator running a skill.
        uncertain = row["status"] == "incomplete" and row.get("error") not in {
            "max_steps", "empty_final_response", "initial_images_unavailable", "task_timeout"}
        return LocalResult(status=row["status"], answer=row.get("answer"),
                           error=row.get("error"), steps=row.get("steps", []),
                           execution_uncertain=uncertain)

    async def verify(self, node: Node, local_id: str, result: LocalResult, session: str) -> Verification:
        goal = node.expected
        if goal.kind == "report":
            observed = any(s.get("event") == "observation" and s.get("session") == session
                           and (s.get("head") or s.get("wrist")) for s in result.steps)
            if observed and result.answer and result.answer.strip():
                return Verification(status="reported", detail="已采集图像并返回答复，未验证文字内容")
            return Verification(status="unverified", detail="缺少同会话观测或回答")

        # A successful model reply alone says nothing about the current physical state.
        last = next((s["action_id"] for s in reversed(result.steps)
                     if s.get("event") == "tool_result" and s.get("action_id")), None)
        if not last or not self.evidence or not re.fullmatch("[0-9a-f]{32}", local_id):
            return Verification(status="unverified", detail="缺少动作 ID 或未配置本地物理记录目录")
        status = await self._get("/status")
        if status["state"]["session"] != session or status.get("last_action_id", last) != last:
            return Verification(status="unverified", detail="会话或最后动作已变化")
        log = self.evidence / local_id / "robot_actions.jsonl"
        sample = await asyncio.to_thread(_after, log, session, last, goal.subject)
        if goal.kind == "inside" and goal.target == "trash_bin":
            matches = sample.get("inside_trash_bin")
        elif goal.kind == "on" and isinstance(sample.get("on_tables"), list):
            matches = goal.target in sample["on_tables"]
        else:
            matches = None
        if type(matches) is not bool or type(sample.get("held")) is not bool:
            return Verification(status="unverified", detail=f"未找到动作 {last} 对应的完整物理检查")
        ok = matches and not sample["held"]
        return Verification(status="verified" if ok else "contradicted",
                            detail=f"action_id={last} {goal.subject} {goal.kind} {goal.target}={matches}, "
                                   f"held={sample['held']}")
