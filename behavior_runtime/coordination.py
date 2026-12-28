"""Validate scene handoffs, then require independent evidence before releasing successors."""
from graphlib import TopologicalSorter
import math

import httpx


def check_config(scene):
    rules = scene.checkpoints
    for key, rule in rules.items():
        if rule.robot not in scene.robots or not set(rule.after) <= rules.keys():
            raise ValueError(f"Invalid robot or predecessor at {key}")
        profile = scene.profiles[scene.robots[rule.robot]["type"]]
        if not set(rule.actions) <= profile["skills"].keys():
            raise ValueError(f"Unavailable action at {key}")
        if rule.finish_at and rule.finish_at not in scene.by_role("navigation_station"):
            raise ValueError(f"Unknown exit station at {key}")
        if rule.placement and (rule.placement.get("object") not in scene.by_role("graspable")
                              or rule.placement.get("target") not in scene.by_role("surface")):
            raise ValueError(f"Invalid placement at {key}")
        for item, container in rule.inside.items():
            if item not in scene.by_role("graspable") or container not in scene.by_role("container"):
                raise ValueError(f"Invalid contents at {key}")
    TopologicalSorter({k: rule.after for k, rule in rules.items()}).prepare()


def match(rules, key, placement):
    if placement:
        return next((k for k, r in rules.items() if r.placement == placement), None)
    return key if key in rules and not rules[key].placement else None


def validate_checkpoints(scene, plan):
    rules = getattr(scene, "checkpoints", {})
    if not rules:
        return
    nodes = {node.id: node for node in plan.tasks}
    parents = {}
    reached = {}
    for key in TopologicalSorter({k: n.depends_on for k, n in nodes.items()}).static_order():
        node = nodes[key]
        goal = node.placement.model_dump() if node.placement else None
        stage = match(rules, key, goal)
        if not stage or stage in reached or node.robot_id != rules[stage].robot:
            raise ValueError(f"节点 {key} 与场景交接要求不匹配")
        parents[key] = set(node.depends_on)
        for parent in node.depends_on:
            parents[key].update(parents[parent])
        for required in rules[stage].after:
            if reached.get(required) not in parents[key]:
                raise ValueError(f"{key} 缺少前置条件 {required}")
        reached[stage] = key
    if missing := rules.keys() - reached.keys():
        raise ValueError(f"协作任务缺少阶段 {sorted(missing)}")


class ReleaseCheck:
    def __init__(self, scene, task):
        self.scene, self.task = scene, task
        rules = getattr(scene, "checkpoints", {})
        self.stage = match(rules, task["node_id"], task.get("placement"))
        self.rule = rules.get(self.stage)
        self.actions = []
        if self.rule:
            task["completion"] = self.rule.model_dump(exclude_none=True, exclude={"robot", "after", "placement"})

    def observe(self, event):
        if self.rule and event["event"] == "tool_result" and event.get("status") == "succeeded" and event.get("action_id"):
            self.actions.append(event["tool"])

    def check(self, state):
        rid = self.task["robot_id"]
        robot = state["robots"][rid]
        if not state["ready"] or state["session"] != self.task["session"] or robot["busy"]:
            raise ValueError("仿真会话已变化或机器人未停稳")
        actions = iter(self.actions)
        for action in self.rule.actions:
            if action not in actions:
                raise ValueError(f"缺少按顺序完成的动作 {action}")
        for field, value in self.rule.state.items():
            if robot.get(field) != value:
                raise ValueError(f"{rid} 状态未达标 {field}={robot.get(field)}，要求 {value}")
        objects = {o["id"]: o for o in state["objects"]}
        if station := self.rule.finish_at:
            offset = self.scene.objects[station]["approach"]["offset_xy"]
            xy = [a + b for a, b in zip(objects[station]["position_m"], offset)]
            if not math.dist(robot["position_m"][:2], xy) <= .13:
                raise ValueError(f"{rid} 未退回 {station} 等待位")
        for item, container in self.rule.inside.items():
            if container not in objects[item]["inside"] or objects[item]["held_by"] is not None:
                raise ValueError(f"{item} 未释放到 {container}")

    async def verify(self, report, snapshot, emit):
        if not self.rule or report.get("status") != "succeeded":
            return report
        reason = None
        state = {}
        try:
            state = await snapshot()
            self.check(state)
        except (ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
            reason = str(exc) or type(exc).__name__
        emit({"event": "release_check", "checkpoint": self.stage, "success": reason is None,
              "failure_reason": reason, "actions": self.actions, "tick": state.get("tick"),
              "robot": state.get("robots", {}).get(self.task["robot_id"])})
        if reason:
            return dict(report, status="failed", success=False, failure_reason=reason)
        return report
