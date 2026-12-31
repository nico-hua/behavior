"""Own the robot workers and the lifetime of a user instruction."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import os
import re
import time

from robot_agent.archive import MessageArchive
from robot_agent.worker import VLMWorker
from central_planner.scheduler import execute

from .planning import Proposal, provenance
from .store import now, write_json

log = logging.getLogger(__name__)


def make_workers(scene, config, url):
    return {rid: VLMWorker(rid, scene, config, url) for rid in scene.robots}


class Runtime:
    def __init__(self, scene, store, planner, config, sim, workers, session=None):
        self.scene, self.store, self.planner, self.config = scene, store, planner, config
        self.sim, self.workers, self.session = sim, workers, session
        self.executors = {rid: ThreadPoolExecutor(1, thread_name_prefix=rid) for rid in workers}
        self.active = self.job = self.cancel = None
        self.pending_reset = None
        self.unconfirmed = set()

    async def snapshot(self):
        response = await self.sim.get("/scene/state")
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or not self.matches(result):
            raise ValueError("等待仿真就绪或场景配置与仿真实例不一致")
        return result

    def matches(self, state):
        session = state.get("session")
        return (isinstance(session, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", session)
                and (not self.session or self.session == session)
                and state.get("digest") == self.scene.digest and state.get("scene_id") == self.scene.id
                and set(state.get("robots", {})) == set(self.workers))

    def available(self, state):
        return bool(state.get("ready") and not self.unconfirmed and not self.store.blocked(state["session"])
                    and not self.pending_reset and not any(r["busy"] for r in state["robots"].values()))

    def start(self, instruction, plan_only, **options):
        # Called with a single event loop and no await between slot check and reservation.
        run = self.store.create(instruction, plan_only, **options)
        self.active = run
        self.cancel = asyncio.Event()
        self.job = asyncio.create_task(self._process(run, self.cancel))
        return run

    async def _dispatch(self, run, task, stop):
        task = dict(task, session=run["session"], run_id=run["id"], plan_version=run["plan_version"],
                    attempt=max(0, len(run["plans"]) - 1), max_local_retries=run["budget"]["max_local_retries"])
        if run.get("reset_count") is not None:
            task["reset_count"] = run["reset_count"]
        if run["recoveries"]:
            task["recovery_id"] = run["recoveries"][-1]["id"]
        uid, rid, tid = run["id"], task["robot_id"], task["task_id"]
        folder = self.store.directory(uid) / "tasks" / tid
        archive = MessageArchive(folder, self.config.api_key)
        write_json(folder / "task.json", self.store.clean(task))
        # The simulator writes evidence before acknowledging each terminal action.
        target = self.store.root / "sessions" / run["session"] / "tasks" / tid
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            (folder / "simulation").symlink_to(os.path.relpath(target, folder), target_is_directory=True)

        def emit(event):
            self.store.emit(uid, dict(event, node_id=task["node_id"], plan_version=task["plan_version"],
                                      attempt=task["attempt"]), tid, rid)

        if run["timing"]["t1_ns"] is None:
            run["timing"]["t1_ns"] = time.monotonic_ns()

        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self.executors[rid], self.workers[rid].run, task, stop, archive, emit)
        deadline = time.monotonic() + self.config.task_timeout + 5
        stopping = None
        while not future.done():
            if time.monotonic() >= deadline:
                stop.set()
            if stop.is_set():
                if stopping is None:
                    stopping = time.monotonic()
                if time.monotonic() - stopping > 8:
                    self.unconfirmed.add(future)
                    future.add_done_callback(self.unconfirmed.discard)
                    return dict(task_id=tid, status="unknown", success=False, summary="",
                                failure_reason="Agent did not confirm stop")
            await asyncio.wait({future}, timeout=.1)
        return future.result()

    async def _fresh(self, run, *, advance=False):
        live = await self.snapshot()
        if advance and "tick" in live:
            tick = live["tick"]
            async with asyncio.timeout(5):
                while live["tick"] <= tick:
                    await asyncio.sleep(.1)
                    live = await self.snapshot()
        if (not self.available(live) or live["session"] != run["session"]
                or live.get("reset_count") != run["reset_count"]):
            raise ValueError("仿真会话、重置次数或机器人可用性已变化")
        return live

    def _recovery(self, run, stage, error):
        recovery = dict(id=len(run["recoveries"]) + 1, cause=stage, error=error,
                        attempt=len(run["plans"]) - 1, plan_version=run["plan_version"])
        run["recoveries"].append(recovery)
        self.store.emit(run["id"], dict(recovery, event="recovery"))
        run["status"] = "planning"
        self.store.save(run)
        # Only feedback from this instruction crosses the online boundary.
        results = [{k: row.get(k) for k in ("node_id", "robot_id", "description", "status", "summary", "failure_reason")}
                   for row in [*run["previous_tasks"], *run["tasks"].values()]
                   if row["status"] != "skipped"]
        return {"stage": stage, "error": error, "results": results}

    async def _attempts(self, run, snapshot, cancel):
        uid = run["id"]
        store = self.store
        budget = run["budget"]["max_replans"]
        feedback = None

        def update(node_id, row):
            version = run["plan_version"]
            row.update(node_id=node_id, plan_version=version, attempt=len(run["plans"]) - 1,
                       description=descriptions[node_id])
            run["tasks"][node_id] = row
            store.save(run, node_id)
            store.emit(uid, {"event": "node", "node_id": node_id, "status": row["status"],
                             "plan_version": version}, row["task_id"], row["robot_id"])

        for index in range(budget + 1):
            if index:
                snapshot = await self._fresh(run, advance=feedback["stage"] == "execution")
            if cancel.is_set():
                return
            proposal = Proposal(store, run)
            try:
                plan = await proposal.generate(self.scene, self.planner, snapshot, feedback)
            except ValueError as exc:
                if cancel.is_set() or index == budget or not proposal.revisable:
                    raise
                feedback = self._recovery(run, "validation", str(exc)[:1024])
                continue
            if cancel.is_set():
                return
            if run["plan_only"]:
                run["status"] = "planned"
                return
            await self._fresh(run)
            if cancel.is_set():
                return
            run["status"] = "running"
            descriptions = {node.id: node.description for node in plan.tasks}
            rows = await execute(plan, lambda task, stop: self._dispatch(run, task, stop), update, cancel)
            failed = next((row for status in ("unknown", "unconfirmed", "failed")
                           for row in rows.values() if row["status"] == status), None)
            if not failed:
                if all(row["status"] == "succeeded" for row in rows.values()):
                    run["status"] = "succeeded"
                elif not cancel.is_set():
                    run.update(status="failed", error="至少一项任务未完成")
                return
            error = failed.get("failure_reason") or "任务执行失败"
            if failed["status"] != "failed" or index == budget or cancel.is_set():
                run.update(status="unconfirmed" if failed["status"] == "unconfirmed" else "failed", error=error)
                return
            feedback = self._recovery(run, "execution", error)

    async def _process(self, run, cancel):
        uid = run["id"]
        folder = self.store.directory(uid)
        try:
            snapshot = await self.snapshot()
            if cancel.is_set():
                run["status"] = "cancelled"
                return
            if not self.available(snapshot):
                raise ValueError("仿真忙碌或存在未确认的动作")
            run["models"] = {"planner": self.planner.model, "agent": self.config.model}
            self.store.record_scene(run, self.scene, snapshot)
            write_json(folder / "provenance.json", provenance())
            await self._attempts(run, snapshot, cancel)
            if cancel.is_set():
                run["status"] = "cancelled"
        except asyncio.CancelledError:
            run["status"] = "cancelled" if cancel.is_set() else "interrupted"
        except Exception as exc:
            error = str(exc)[:1024] if isinstance(exc, ValueError) else type(exc).__name__
            run.update(status="failed", error=error)
            log.warning("Run %s failed (%s)", uid, type(exc).__name__)
        finally:
            try:
                if run["session"] and not run["plan_only"]:
                    try:
                        final = await self.snapshot()
                        if run["timing"]["t1_ns"] and "tick" in final and run["status"] != "cancelled":
                            first_tick = final["tick"]
                            async with asyncio.timeout(5):
                                while final["tick"] <= first_tick:
                                    await asyncio.sleep(.1)
                                    final = await self.snapshot()
                        if final["session"] != run["session"] or final.get("reset_count") != run["reset_count"]:
                            raise ValueError("终态来自不同的仿真轮次")
                        write_json(folder / "final_snapshot.json", self.store.clean(final))
                    except (Exception, asyncio.CancelledError) as exc:
                        run["snapshot_error"] = type(exc).__name__
                        if run["status"] == "succeeded":
                            run.update(status="unconfirmed", error="无法归档同一轮仿真终态")
                timing = run["timing"]
                t0, t1, t2 = timing["t0_ns"], timing["t1_ns"], time.monotonic_ns()
                timing.update(t2_ns=t2, total_ms=(t2 - t0) / 1e6,
                              planning_ms=(t1 - t0) / 1e6 if t1 else None,
                              execution_ms=(t2 - t1) / 1e6 if t1 else None)
                run["ended_at"] = now()
                for row in run["tasks"].values():
                    if row["status"] in ("running", "pending"):
                        row["status"] = "unknown" if row["status"] == "running" else "skipped"
                self.store.save(run)
                self.store.emit(uid, {"event": "finished", "status": run["status"]})
            finally:
                self.active = None

    def request_cancel(self):
        self.cancel.set()
        # A model request has no physical effect. For dispatched nodes use
        # cooperative cancellation and wait for each worker's confirmation.
        if self.active["status"] == "planning" and self.active["session"]:
            self.job.cancel()
        self.active["status"] = "cancelling"
        self.store.save(self.active)

    async def close(self):
        if self.active:
            self.request_cancel()
        if self.job:
            await asyncio.gather(self.job, return_exceptions=True)
        for pool in self.executors.values():
            pool.shutdown(wait=False, cancel_futures=True)
