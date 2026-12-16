"""Validate the complete graph before offering any work to an adapter."""
from graphlib import CycleError, TopologicalSorter

from .models import Fleet, Node, Plan, Profile, Scene


def capable(profile: Profile, node: Node) -> bool:
    goal = node.expected
    rule = profile.outcomes.get(goal.kind)
    skills = set(node.required_skills)
    if not rule or not set(rule.requires) <= skills <= profile.skills.keys():
        return False
    if goal.kind == "report" and any(not profile.skills[s].read_only for s in skills):
        return False
    if rule.subjects is not None and goal.subject not in rule.subjects:
        return False
    if rule.targets is None:
        return goal.target is None
    return goal.target in rule.targets


class DAG:
    def __init__(self, plan: Plan, scene: Scene, fleet: Fleet):
        self.plan, self.scene, self.fleet = plan, scene, fleet
        self.nodes = {task.id: task for task in plan.tasks}
        if len(self.nodes) != len(plan.tasks):
            raise ValueError("任务 ID 重复")
        self.candidates = {}
        resources = set(fleet.resources) | scene.objects.keys()
        for key, task in self.nodes.items():
            missing = set(task.depends_on) - self.nodes.keys()
            if missing:
                raise ValueError(f"{key} 依赖不存在 {sorted(missing)}")
            unknown = (set(task.objects) - scene.objects.keys()) | (set(task.resources) - resources)
            if unknown:
                raise ValueError(f"{key} 引用未知物体或资源 {sorted(unknown)}")
            self.candidates[key] = {r.id for r in fleet.robots if capable(fleet.models[r.model], task)}
            if not self.candidates[key]:
                raise ValueError(f"{key} 没有能独立完成该子目标的机器人，请检查技能、物体及结果类型")
        try:
            self.order = tuple(TopologicalSorter({k: n.depends_on for k, n in self.nodes.items()}).static_order())
        except CycleError as exc:
            raise ValueError(f"任务依赖存在环路 {exc.args[1]}") from exc

    def ready(self, succeeded: set[str]) -> set[str]:
        return {k for k, n in self.nodes.items() if k not in succeeded and set(n.depends_on) <= succeeded}
