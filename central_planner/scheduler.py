"""Event-driven execution of a robot-assigned DAG in a single control process."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from graphlib import TopologicalSorter
import threading
from uuid import uuid4

from .models import Plan


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _result(worker: asyncio.Task, task_id: str) -> dict:
    """Only a consistent report for this exact assignment can release dependencies."""
    try:
        data = worker.result()
    except (asyncio.CancelledError, Exception) as exc:
        return {"status": "unknown", "failure_reason": f"机器人执行结果未确认 {type(exc).__name__}"}
    if (not isinstance(data, dict) or data.get("task_id") != task_id
            or data.get("status") not in ("succeeded", "failed", "unknown", "cancelled", "unconfirmed")
            or data.get("success") is not (data["status"] == "succeeded")
            or (data["success"] and data.get("failure_reason"))
            or any(data.get(k) is not None and not isinstance(data[k], str) for k in ("summary", "failure_reason"))):
        return {"status": "unknown", "failure_reason": "机器人上报的 ID 或执行结果无效"}
    return {k: data.get(k) for k in ("status", "summary", "failure_reason", "evidence_refs",
                                    "local_retries") if k in data or k in ("summary", "failure_reason")}


async def execute(plan: Plan, dispatch: Callable[[dict, threading.Event], Awaitable[dict]],
                  on_change: Callable[[str, dict], None], cancel: asyncio.Event) -> dict[str, dict]:
    """Run ready nodes on distinct robots. The dispatcher owns worker timeouts and stop confirmation."""
    nodes = {node.id: node for node in plan.tasks}
    order = TopologicalSorter({key: node.depends_on for key, node in nodes.items()})
    order.prepare()
    rows = {}

    def update(key, **changes):
        rows[key].update(changes)
        on_change(key, rows[key].copy())

    for key, node in nodes.items():
        rows[key] = {"task_id": uuid4().hex, "robot_id": node.robot_id, "status": "pending",
                     "summary": None, "failure_reason": None, "started_at": None, "ended_at": None}
        on_change(key, rows[key].copy())

    # get_ready() only yields each node once, so retain nodes waiting for their robot.
    ready: set[str] = set()
    active: dict[asyncio.Task, str] = {}
    stops: dict[str, threading.Event] = {}

    def stop_workers():
        for key in active.values():
            stops[key].set()

    cancel_waiter = asyncio.create_task(cancel.wait())
    try:
        failure = None
        while order.is_active() and failure is None and not cancel.is_set():
            ready.update(order.get_ready())
            busy = {nodes[key].robot_id for key in active.values()}
            for key, node in nodes.items():
                if key not in ready or node.robot_id in busy:
                    continue
                ready.remove(key)
                busy.add(node.robot_id)
                fields = ("task_id", "robot_id", "status", "summary", "evidence_refs")
                summaries = {
                    parent: {k: rows[parent][k] for k in fields if k in rows[parent]}
                    for parent in node.depends_on
                }
                task = {"node_id": key, "task_id": rows[key]["task_id"], "robot_id": node.robot_id,
                        "description": node.description, "dependency_results": summaries}
                update(key, status="running", started_at=_now())
                stops[key] = threading.Event()
                active[asyncio.create_task(dispatch(task, stops[key]))] = key

            if not active:
                continue
            await asyncio.wait({*active, cancel_waiter}, return_when=asyncio.FIRST_COMPLETED)
            # Process the entire completion batch before considering any new dispatch.
            for worker in list(active):
                if not worker.done():
                    continue
                key = active.pop(worker)
                result = _result(worker, rows[key]["task_id"])
                if result["status"] == "succeeded":
                    order.done(key)
                elif failure is None:
                    failure = f"节点 {key} 未成功，后续任务已停止"
                    stop_workers()
                update(key, **result, ended_at=_now())

        if failure is not None or cancel.is_set():
            stop_workers()
            for key, row in rows.items():
                if row["status"] == "pending":
                    update(key, status="skipped", failure_reason=failure or "任务已取消", ended_at=_now())
            # Cancelling asyncio wrappers would lose track of still-running worker threads.
            while active:
                done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                for worker in done:
                    key = active.pop(worker)
                    update(key, **_result(worker, rows[key]["task_id"]), ended_at=_now())
    finally:
        cancel_waiter.cancel()
        stop_workers()
        await asyncio.gather(cancel_waiter, *active, return_exceptions=True)
    return rows
