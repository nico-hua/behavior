"""Check declared transfers before dispatch and measured placements before DAG release."""
from __future__ import annotations

import asyncio
from graphlib import TopologicalSorter
import math

import httpx

_STABILITY = {"samples": 3, "drift_m": .005, "speed_m_s": .02, "spin_rad_s": .3}


def validate_placements(scene, plan, snapshot):
    """Walk the declared deliveries in dependency order, including forward references."""
    nodes = {node.id: node for node in plan.tasks}
    graph = {key: node.depends_on for key, node in nodes.items()}
    ancestors, previous = {}, {}
    initial = {row["id"]: row.get("on", []) for row in snapshot["objects"]}
    # An exclusive surface must be cleared by a dependency, not just visited
    # earlier in one possible topological order.
    slots = {surface: {obj for obj, supports in initial.items() if surface in supports}
             for surface in scene.by_role("single_slot")}
    last_access = {}
    for key in TopologicalSorter(graph).static_order():
        node = nodes[key]
        ancestors[key] = set(node.depends_on)
        for parent in node.depends_on:
            ancestors[key].update(ancestors[parent])
        if node.placement is None:
            continue
        obj, target = node.placement.object, node.placement.target
        robot = scene.robots[node.robot_id]
        place_tool = "place_container" if obj in scene.by_role("container") else "place_on"
        if (obj == target or obj not in scene.by_role("graspable") or target not in scene.by_role("surface")
                or place_tool not in scene.profiles[robot["type"]]["skills"]):
            raise ValueError(f"{key} 的放置目标或机器人技能不匹配 ({obj} → {target})")
        if obj in previous:
            if previous[obj].id not in ancestors[key]:
                raise ValueError(f"{key} 和 {previous[obj].id} 搬运同一物品 {obj}，缺少先后依赖")
            source = [previous[obj].placement.target]
        else:
            # Observations or deliveries of other items cannot change this item's support.
            source = initial.get(obj, [])
        if workspace := robot.get("workspace"):
            reachable = workspace["reachable_surfaces"]
            if target not in reachable or (source and set(source).isdisjoint(reachable)):
                raise ValueError(f"{key} 的取放表面超出 {node.robot_id} 工作空间 ({source} → {target})")
        for surface in slots.keys() & {*source, target}:
            prior = last_access.get(surface)
            if prior and prior not in ancestors[key]:
                raise ValueError(f"{key} 与 {prior} 使用同一单物品台面 {surface}，缺少先后依赖")
            slots[surface].discard(obj)
            last_access[surface] = key
        if target in slots:
            if slots[target]:
                raise ValueError(f"{key} 需要先清空 {target}，仍有 {sorted(slots[target])}")
            slots[target].add(obj)
        previous[obj] = node


class PlacementCheck:
    """One dispatch, one physical postcondition. Observe tool results without replaying logs."""

    def __init__(self, scene, task):
        self.scene = scene
        self.task = task
        self.robot = scene.robots[task["robot_id"]]
        self.goal = task.get("placement")
        self.attempt = self.action = None
        self.samples = []

    def observe(self, event):
        if event.get("tool") not in ("place_on", "place_container"):
            return
        if event["event"] == "tool_call":
            self.attempt = event
            self.action = None
        elif (event["event"] == "tool_result" and self.attempt
              and self.attempt["step"] == event["step"] and event["status"] == "succeeded"):
            self.action = event.get("action_id")

    async def verify(self, report, snapshot, stop, emit):
        if report.get("status") != "succeeded" or report.get("task_id") != self.task["task_id"]:
            return report
        # Older four-field plans still get physical checks in configured workspaces.
        if self.goal is None and self.attempt and self.robot.get("workspace"):
            self.goal = self.attempt["arguments"]
        if self.goal is None:
            return report
        obj, target = self.goal["object"], self.goal["target"]
        limits = dict(_STABILITY, max_tilt_deg=self.scene.objects[obj].get("max_tilt_deg"),
                      placement_radius_m=self.scene.objects[target].get("placement_radius_m"),
                      require_retracted="retract" in self.scene.profiles[self.robot["type"]]["skills"])
        reason = None
        try:
            if not self.action or not self.goal.items() <= self.attempt["arguments"].items():
                raise ValueError("没有与计划目标匹配的成功 place_on 或 place_container 动作")
            async with asyncio.timeout(10):
                await self._sample(snapshot, stop, limits)
        except TimeoutError:
            reason = "仿真未及时提供足够的新鲜稳定帧"
        except ValueError as exc:
            reason = str(exc)
        except (KeyError, TypeError, httpx.HTTPError) as exc:
            reason = f"仿真状态不可用 ({type(exc).__name__})"
        if stop.is_set():
            return dict(report, status="cancelled", success=False, failure_reason="校验已取消")
        emit({"event": "placement_check", "placement": self.goal, "placement_action_id": self.action, "limits": limits,
              "success": reason is None, "failure_reason": reason, "samples": self.samples})
        if reason is not None:
            return dict(report, status="failed", success=False, summary="",
                        failure_reason=f"放置校验失败 ({obj} → {target})：{reason}")
        return report

    async def _sample(self, snapshot, stop, limits):
        rid = self.task["robot_id"]
        obj, target = self.goal["object"], self.goal["target"]
        tilt, radius = limits["max_tilt_deg"], limits["placement_radius_m"]
        tick, resets = None, None
        while not stop.is_set():
            state = await snapshot()
            if not state["ready"] or state["session"] != self.task["session"]:
                raise ValueError("仿真未就绪或会话已切换")
            if tick is None:
                # Discard the first snapshot. It may predate the last action.
                tick, resets = state["tick"], state["reset_count"]
            elif state["reset_count"] != resets or state["tick"] < tick:
                raise ValueError("仿真校验期间发生重置")
            elif state["tick"] > tick:
                tick = state["tick"]
                robot = state["robots"][rid]
                objects = {row["id"]: row for row in state["objects"]}
                item = objects[obj]
                center = item["aabb_center_m"]
                surface = objects[target]
                point = surface.get("aabb_center_m") or surface["position_m"]
                distance = math.dist(center[:2], point[:2])
                q = item["orientation_xyzw"]
                if not math.isclose(math.hypot(*q), 1, abs_tol=1e-3):
                    raise ValueError("物体姿态无效")
                angle = math.degrees(math.acos(max(-1., 1 - 2 * (q[0] ** 2 + q[1] ** 2))))
                speed = math.hypot(*item["linear_velocity_m_s"])
                spin = math.hypot(*item["angular_velocity_rad_s"])
                self.samples.append({"tick": tick, "center_m": center, "on": item["on"],
                                     "held_by": item["held_by"], "retracted": robot.get("retracted"),
                                     "tilt_deg": angle, "offset_m": distance,
                                     "speed_m_s": speed, "spin_rad_s": spin})
                if robot["busy"] or (limits["require_retracted"] and robot.get("retracted") is not True):
                    raise ValueError(f"{rid} 仍在执行动作或机械臂尚未撤回")
                if item["held_by"] is not None or target not in item["on"]:
                    raise ValueError("物体仍被夹持或不在目标表面")
                if tilt is not None and angle > tilt:
                    raise ValueError(f"物体倾斜 {angle:.1f}°，超过 {tilt}°")
                if radius is not None and distance > radius:
                    raise ValueError(f"距表面中心 {distance:.3f} m，超过 {radius} m")
                if (speed > limits["speed_m_s"] or spin > limits["spin_rad_s"]
                        or math.dist(center, self.samples[0]["center_m"]) > limits["drift_m"]):
                    raise ValueError("物体仍在移动或旋转")
                if len(self.samples) == limits["samples"]:
                    return
            await asyncio.sleep(.1)
