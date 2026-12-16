"""Event-driven, single-owner scheduling for one validated DAG."""
import asyncio
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal
from uuid import uuid4

from pydantic import Field

from .adapters import Adapter, Busy, Rejected, states
from .dag import DAG
from .models import Node, Plan, Record, Verification


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class TaskRecord(Record):
    status: str = "pending"
    robot_id: str | None = None
    local_id: str | None = None
    local_status: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    answer: str | None = None
    error: str | None = None
    verification: Verification | None = None

    def finish(self, status, error=None):
        self.status, self.error, self.ended_at = status, error, now()


class Run(Record):
    id: str = Field(default_factory=lambda: uuid4().hex)
    instruction: str
    plan_only: bool = False
    session: str | None = None
    plan: Plan | None = None
    tasks: dict[str, TaskRecord] = Field(default_factory=dict)
    started_at: str = Field(default_factory=now)
    ended_at: str | None = None
    status: Literal["planning", "planned", "running", "succeeded", "failed", "interrupted"] = "planning"
    error: str | None = None
    summary: dict[str, int] = Field(default_factory=dict)

    def save(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (self.id + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)


async def _perform(agent: Adapter, node: Node, row: TaskRecord, session: str,
                   interval: float, notify: Callable[[], None]):
    # Submit exactly once. An ambiguous acknowledgement must never cause a replay.
    row.local_id = await agent.submit(node)
    row.local_status = "queued"
    notify()
    while True:
        result = await agent.poll(row.local_id)
        if result.status not in ("queued", "running", "cancelling"):
            break
        if row.local_status != result.status:
            row.local_status = result.status
            notify()
        await asyncio.sleep(interval)

    row.local_status, row.answer = result.status, result.answer
    if result.execution_uncertain or result.status != "succeeded":
        # An interrupted agent may still have a physical operation in flight.
        state = "unknown" if result.execution_uncertain else "failed"
        row.finish(state, result.error or result.answer or result.status)
        return
    try:
        row.verification = await agent.verify(node, row.local_id, result, session)
    except Exception as exc:
        row.finish("unverified", f"验收失败 {type(exc).__name__}: {exc}")
        return
    verdict = row.verification
    if verdict.status == "verified" or (verdict.status == "reported" and node.expected.kind == "report"):
        row.finish("succeeded")
    else:
        row.finish("failed" if verdict.status == "contradicted" else "unverified", verdict.detail)


async def execute(dag: DAG, agents: dict[str, Adapter], instruction: str | Run, *,
                  poll_interval: float = 1, wait_timeout: float = 60, task_timeout: float = 660,
                  on_change: Callable[[Run], None] | None = None) -> Run:
    """Only this loop reserves/releases robots and locks. Workers own their task record."""
    if min(poll_interval, wait_timeout, task_timeout) <= 0:
        raise ValueError("轮询间隔和等待上限必须大于 0")
    if set(agents) != {r.id for r in dag.fleet.robots}:
        raise ValueError("适配器与机器人配置不匹配")
    run = Run(instruction=instruction) if isinstance(instruction, str) else instruction
    if run.plan_only or run.status != "planning":
        raise ValueError("只能执行尚未派发的正式任务")
    run.session, run.plan, run.status = dag.scene.session, dag.plan, "running"
    run.tasks = {key: TaskRecord() for key in dag.order}
    rows = run.tasks
    pending = set(rows)
    active: dict[str, asyncio.Task] = {}
    quarantined: set[str] = set()
    waiting_since: dict[str, float] = {}
    retry_after: dict[str, float] = {}
    skill_count = {r.id: len(dag.fleet.models[r.model].skills) for r in dag.fleet.robots}

    def notify():
        if on_change:
            on_change(run)

    notify()
    try:
        while pending or active:
            # A missing acknowledgement or timeout holds both locks until this run ends.
            held = set(active) | quarantined
            used = {rows[k].robot_id for k in held}
            locked = {res for k in held for res in dag.nodes[k].resources}
            unsafe = {res for k in quarantined for res in dag.nodes[k].resources}
            lost = {rows[k].robot_id for k in quarantined}
            for key in dag.order:
                if key not in pending:
                    continue
                task = dag.nodes[key]
                bad = [p for p in task.depends_on if rows[p].status in
                       ("failed", "unknown", "unverified", "blocked")]
                if bad or unsafe.intersection(task.resources) or dag.candidates[key] <= lost:
                    reason = f"前置任务未通过 {bad}" if bad else "机器人或独占资源仍可能被未确认的任务占用"
                    rows[key].finish("blocked", reason)
                    pending.remove(key)
                    notify()

            ready = dag.ready({k for k, row in rows.items() if row.status == "succeeded"}) & pending
            eligible = {k for k in ready if not locked.intersection(dag.nodes[k].resources)}
            available = await states({r: agent for r, agent in agents.items()
                                      if r not in used and any(r in dag.candidates[k] for k in eligible)
                                      and retry_after.get(r, 0) <= time.monotonic()})
            idle = {r for r, s in available.items() if s.online and not s.busy
                    and (s.session is None or s.session == run.session)}
            # Fewest available candidates first. Preserve robots with more skills.
            for key in sorted(eligible, key=lambda k: (len(dag.candidates[k] & idle), k)):
                node = dag.nodes[key]
                choices = dag.candidates[key] & idle
                # Waiting behind work we have assigned is not an external outage.
                if locked.intersection(node.resources) or (not choices and dag.candidates[key] & (used - lost)):
                    waiting_since.pop(key, None)
                    continue
                started = waiting_since.setdefault(key, time.monotonic())
                if time.monotonic() - started >= wait_timeout:
                    rows[key].finish("failed", "等待同一场景下的在线空闲机器人超时")
                    pending.remove(key)
                    notify()
                    continue
                if not choices:
                    continue
                robot = min(choices, key=lambda r: (skill_count[r], r))
                idle.remove(robot)
                used.add(robot)
                locked.update(node.resources)
                pending.remove(key)
                rows[key] = TaskRecord(status="running", robot_id=robot, started_at=now())
                notify()
                work = _perform(agents[robot], node, rows[key], run.session, poll_interval, notify)
                active[key] = asyncio.create_task(asyncio.wait_for(work, task_timeout))

            if not active:
                if eligible & pending:
                    await asyncio.sleep(poll_interval)
                continue
            timeout = poll_interval if eligible & pending else None
            done, _ = await asyncio.wait(active.values(), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            for key in sorted(k for k, future in active.items() if future in done):
                row = rows[key]
                try:
                    active.pop(key).result()
                except Busy:
                    retry_after[row.robot_id] = time.monotonic() + poll_interval
                    rows[key] = TaskRecord()
                    pending.add(key)
                except Rejected as exc:
                    row.finish("failed", str(exc))
                except Exception as exc:
                    row.finish("unknown", f"执行超时或通信结果未知 {type(exc).__name__}: {exc}")
                if row.status == "unknown":
                    quarantined.add(key)
                notify()
    finally:
        for future in active.values():
            future.cancel()
        await asyncio.gather(*active.values(), return_exceptions=True)
    run.ended_at = now()
    run.summary = dict(Counter(row.status for row in rows.values()))
    run.status = "succeeded" if set(run.summary) == {"succeeded"} else "failed"
    notify()
    return run
