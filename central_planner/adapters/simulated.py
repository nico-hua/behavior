"""Small, shared in-memory world for offline scheduling exercises."""
import time
from uuid import uuid4

from ..models import LocalResult, Node, RobotState, Scene, Verification
from . import Busy


class SimulatedAdapter:
    def __init__(self, world: Scene):
        self.world = world
        self.active = None

    async def scene(self) -> Scene:
        return self.world.model_copy(deep=True)

    async def state(self) -> RobotState:
        return RobotState(online=True, busy=self.active is not None, session=self.world.session,
                          position_m=[0., 0., 0.], yaw_rad=0.)

    async def submit(self, node: Node) -> str:
        if self.active:
            raise Busy()
        local_id = uuid4().hex
        self.active = (local_id, node, time.monotonic() + .12)
        return local_id

    async def poll(self, local_id: str) -> LocalResult:
        uid, node, end = self.active
        if local_id != uid:
            raise ValueError("模拟任务 ID 不匹配")
        if time.monotonic() < end:
            return LocalResult(status="running")
        self.active = None
        goal = node.expected
        if goal.kind == "report":
            observed = {k: self.world.objects[k].state for k in node.objects}
            return LocalResult(status="succeeded", answer=f"模拟观察 {observed}")
        if goal.kind not in ("on", "inside") or not goal.target:
            return LocalResult(status="failed", error="模拟环境不支持该结果")
        obj = self.world.objects[goal.subject]
        obj.state = {goal.kind: goal.target}
        obj.position_m = self.world.objects[goal.target].position_m.copy()
        return LocalResult(status="succeeded", answer=f"模拟搬运 {goal.subject} → {goal.target}")

    async def verify(self, node: Node, local_id: str, result: LocalResult, session: str) -> Verification:
        goal = node.expected
        if goal.kind == "report":
            return Verification(status="reported", detail="模拟观察报告")
        matches = self.world.objects[goal.subject].state.get(goal.kind) == goal.target
        return Verification(status="verified" if matches else "contradicted", detail="仅检查模拟世界状态")
