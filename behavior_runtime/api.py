"""User-facing API. One controller per shared scene, one active run at a time."""
from contextlib import asynccontextmanager
import asyncio
import re
import time

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import AliasChoices, Field

from central_planner.models import ID, Record, Text
from .config import Stream, Vec3
from .runtime import Runtime, make_workers
from .sim.viewer import initial_view
from .store import Store
from .web import install_console, require_same_origin


class Submission(Record):
    task: Text = Field(validation_alias=AliasChoices("task", "instruction"))
    plan_only: bool = False
    pair_id: ID | None = None
    max_replans: int = Field(default=0, ge=0, le=3)
    max_local_retries: int = Field(default=1, ge=0, le=5)


class CameraView(Stream):
    camera_eye: Vec3
    camera_target: Vec3


def create_app(scene, records, *, planner, config, sim_url="http://127.0.0.1:18765",
               sim_transport=None, workers=None, session=None, secrets=()):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal runtime
        selected = workers if workers is not None else make_workers(scene, config, sim_url)
        store = Store(records, (*secrets, config.api_key))
        async with httpx.AsyncClient(base_url=sim_url, transport=sim_transport, timeout=5, trust_env=False) as client:
            runtime = Runtime(scene, store, planner, config, client, selected, session)
            try:
                yield
            finally:
                await runtime.close()
                store.close()

    runtime = None
    app = FastAPI(title="Behavior · 多机器人规划与执行", version="1.0", lifespan=lifespan,
                  dependencies=[Depends(require_same_origin)])
    gate = asyncio.Lock()

    def busy():
        if runtime.active:
            raise HTTPException(409, {"active_task_id": runtime.active["id"]})

    async def simulator(method, path, **options):
        try:
            response = await runtime.sim.request(method, path, **options)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            raise HTTPException(exc.response.status_code, "仿真请求被拒绝") from None
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "仿真服务未就绪") from None

    async def state():
        try:
            snapshot = await runtime.snapshot()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "仿真未就绪，或场景配置、会话和机器人清单不匹配") from None
        if runtime.pending_reset:
            uid, old_session = runtime.pending_reset
            if snapshot["session"] == old_session:
                row = await simulator("GET", "/actions/" + uid)
                if row["status"] == "succeeded":
                    runtime.store.clear_block(old_session)
                if row["status"] not in ("queued", "running"):
                    runtime.pending_reset = None
            else:
                runtime.pending_reset = None
        return snapshot

    install_console(app, records, state)

    @app.get("/health")
    async def health():
        try:
            current = await state()
        except HTTPException as exc:
            current, reason = {}, exc.detail
        else:
            reason = None
        available = bool(current and not runtime.active and runtime.available(current))
        return {"ok": True, "ready": available and planner is not None and config.configured,
                "scene_id": scene.id, "session": current.get("session"),
                "simulation_ready": current.get("ready", False), "planner_configured": planner is not None,
                "agent_configured": config.configured, "active_task_id": runtime.active and runtime.active["id"],
                "busy": bool(runtime.active or runtime.pending_reset), "detail": reason,
                "requires_reset": bool(current and runtime.store.blocked(current["session"])),
                "stream": current.get("stream", {})}

    @app.get("/scene")
    async def scene_state():
        current = await state()
        return {**current, "description": scene.description, "default_viewer": initial_view(**scene.stream)}

    @app.get("/stream")
    async def stream():
        return (await state())["stream"]

    @app.put("/viewer/camera", status_code=202)
    async def set_view(view: CameraView):
        """调整 WebRTC 全景视角，执行结果见 GET /scene 的 viewer 字段。"""
        await state()
        return await simulator("PUT", "/viewer/camera", json=view.model_dump())

    @app.get("/robots")
    async def robots():
        live = (await state())["robots"]
        active = runtime.active
        return {uid: {**spec, **live[uid], "agent_task_id": next((
            row["task_id"] for row in (active or {}).get("tasks", {}).values()
            if row["robot_id"] == uid and row["status"] == "running"), None)}
                for uid, spec in scene.robots.items()}

    @app.post("/tasks", status_code=202)
    async def submit(body: Submission, response: Response):
        """生成 DAG。plan_only=true 时只规划并归档。"""
        received_ns = time.monotonic_ns()
        async with gate:
            busy()
            if not planner or not (config.configured or body.plan_only):
                raise HTTPException(503, "请检查 PLANNER_* 与 VLM_* 配置")
            if not runtime.available(await state()):
                raise HTTPException(409, "仿真或机器人忙碌，或存在未确认的动作，请检查 /health")
            run = runtime.start(body.task, body.plan_only, received_ns=received_ns, pair_id=body.pair_id,
                                max_replans=body.max_replans, max_local_retries=body.max_local_retries)
        response.headers["Location"] = "/tasks/" + run["id"]
        return {k: run[k] for k in ("id", "status", "plan_only", "started_at")}

    @app.get("/tasks")
    async def recent(limit: int = Query(20, ge=1, le=200), details: bool = False):
        """近期任务。details=true 时附带指令、场景、规划模式、结束时间和节点统计。"""
        return {"runs": runtime.store.recent(limit, details=details)}

    def lookup(uid):
        run = runtime.store.get(uid)
        if not run:
            raise HTTPException(404, "未知任务")
        return run

    @app.get("/tasks/{uid}")
    async def status(uid: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return lookup(uid)

    @app.get("/tasks/{uid}/events")
    async def events(uid: str, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000)):
        lookup(uid)
        return {"events": runtime.store.events(uid, after, limit)}

    @app.post("/tasks/{uid}/cancel", status_code=202)
    async def cancel(uid: str):
        lookup(uid)
        if not runtime.active or runtime.active["id"] != uid:
            raise HTTPException(409, "任务已经结束")
        runtime.request_cancel()
        return {"id": uid, "status": "cancelling"}

    @app.post("/reset", status_code=202)
    async def reset(response: Response):
        """空闲时恢复场景初始快照。会重置所有机器人。"""
        async with gate:
            busy()
            current = await state()
            if runtime.pending_reset or runtime.unconfirmed:
                raise HTTPException(409, "重置或停止操作尚未完成")
            row = await simulator("POST", "/reset")
            runtime.pending_reset = (row["id"], current["session"])
        response.headers["Location"] = "/resets/" + row["id"]
        return row

    @app.get("/resets/{uid}")
    async def reset_status(uid: str):
        if not re.fullmatch("[a-f0-9]{32}", uid):
            raise HTTPException(404, "未知重置 ID")
        return await simulator("GET", "/actions/" + uid)

    return app
