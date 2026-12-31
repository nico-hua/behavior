"""Own the robot workers and the lifetime of a user instruction."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import os
import re
import time

from model_options import model_result
from robot_agent.archive import MessageArchive
from robot_agent.worker import VLMWorker
from central_planner.scheduler import execute

from .placement import PlacementCheck, validate_placements
from .coordination import ReleaseCheck, validate_checkpoints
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

    def start(self, instruction, plan_only):
        # Called with a single event loop and no await between slot check and reservation.
        run = self.store.create(instruction, plan_only)
        self.active = run
        self.cancel = asyncio.Event()
        self.job = asyncio.create_task(self._process(run, self.cancel))
        return run

    async def _dispatch(self, run, task, stop):
        task = dict(task, session=run["session"], run_id=run["id"])
        uid, rid, tid = run["id"], task["robot_id"], task["task_id"]
        folder = self.store.directory(uid) / "tasks" / tid
        archive = MessageArchive(folder, self.config.api_key)
        write_json(folder / "task.json", self.store.clean(task))
        # The simulator writes evidence before acknowledging each terminal action.
        target = self.store.root / "sessions" / run["session"] / "tasks" / tid
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            (folder / "simulation").symlink_to(os.path.relpath(target, folder), target_is_directory=True)

        check = PlacementCheck(self.scene, task)
        release = ReleaseCheck(self.scene, task)

        def emit(event):
            check.observe(event)
            release.observe(event)
            self.store.emit(uid, dict(event, node_id=task["node_id"]), tid, rid)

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
        report = await check.verify(future.result(), self.snapshot, stop, emit)
        return await release.verify(report, self.snapshot, emit)

    async def _process(self, run, cancel):
        uid = run["id"]
        store = self.store
        planning = store.directory(uid) / "planning"
        request = None

        def finish_request(reply):
            nonlocal request
            if request is not None:
                payload, started = request
                request = None
                store.emit(uid, model_result("planner", payload, started, reply))

        def record(key, data):
            nonlocal request
            if key == "model_response":
                finish_request(data)
            write_json(planning / (key + ".json"), store.clean(data, model=True))
            if key == "prompt":
                request = data, time.monotonic()

        def update(node_id, row):
            run["tasks"][node_id] = row
            store.save(run, node_id)
            store.emit(uid, {"event": "node", "node_id": node_id, "status": row["status"]},
                       row["task_id"], row["robot_id"])

        try:
            snapshot = await self.snapshot()
            if cancel.is_set():
                run["status"] = "cancelled"
                return
            if not self.available(snapshot):
                raise ValueError("仿真忙碌或存在未确认的动作")
            run["models"] = {"planner": self.planner.model, "agent": self.config.model}
            store.record_scene(run, self.scene, snapshot)
            store.emit(uid, {"event": "planning"})
            try:
                plan = await self.planner.generate(run["instruction"], self.scene.context(snapshot), record)
            finally:
                # Cancellation can interrupt the HTTP request before a response is recorded.
                finish_request(None)
            plan.validate_for(set(self.workers))
            validate_placements(self.scene, plan, snapshot)
            validate_checkpoints(self.scene, plan)
            run["plan"] = plan.model_dump(exclude_none=True)
            record("dag", run["plan"])
            record("validation", {"ok": True})
            if cancel.is_set():
                run["status"] = "cancelled"
            elif run["plan_only"]:
                run["status"] = "planned"
            else:
                live = await self.snapshot()
                if cancel.is_set():
                    run["status"] = "cancelled"
                    return
                if (not self.available(live) or live["session"] != snapshot["session"]
                        or live.get("reset_count") != snapshot.get("reset_count")):
                    raise ValueError("规划期间仿真会话、重置次数或机器人可用性已变化")
                run["status"] = "running"
                await execute(plan, lambda task, stop: self._dispatch(run, task, stop), update, cancel)
                rows = run["tasks"].values()
                failure = next((r for r in rows if r["status"] in ("failed", "unknown")), None)
                if failure:
                    run.update(status="failed", error=failure.get("failure_reason") or "任务执行失败")
                elif cancel.is_set():
                    run["status"] = "cancelled"
                elif rows and all(row["status"] == "succeeded" for row in rows):
                    run["status"] = "succeeded"
                else:
                    run.update(status="failed", error="至少一项任务未完成")
        except asyncio.CancelledError:
            run["status"] = "cancelled" if cancel.is_set() else "interrupted"
        except Exception as exc:
            error = str(exc)[:1024] if isinstance(exc, ValueError) else type(exc).__name__
            run.update(status="failed", error=error)
            if not run["plan"]:
                record("validation", {"ok": False, "error": error})
            log.warning("Run %s failed (%s)", uid, type(exc).__name__)
        finally:
            run["ended_at"] = now()
            for row in run["tasks"].values():
                if row["status"] in ("running", "pending"):
                    row["status"] = "unknown" if row["status"] == "running" else "skipped"
            try:
                store.save(run)
                store.emit(uid, {"event": "finished", "status": run["status"]})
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
