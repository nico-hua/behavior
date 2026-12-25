"""Single-process HTTP entry point for user instructions."""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import re

from fastapi import FastAPI, HTTPException, Response
import httpx
from pydantic import AliasChoices, Field, ValidationError

from .adapters.registry import connect
from .models import Fleet, Record, Text
from .planner import ModelConfig, generate, observe
from .scheduler import Run, execute, now

ROOT = Path(__file__).resolve().parent
log = logging.getLogger(__name__)


class Submission(Record):
    task: Text = Field(validation_alias=AliasChoices("task", "instruction"))
    plan_only: bool = False


def interrupt(run: Run, *, stale: bool = False):
    run.status, run.ended_at = "interrupted", None if stale else now()
    run.error = "中心服务中断，未自动重发。请核对本地任务及机器人状态。"
    for row in run.tasks.values():
        if row.status in ("running", "pending"):
            row.status = "unknown" if row.status == "running" else "blocked"
            row.error, row.ended_at = run.error, run.ended_at
    run.summary = dict(Counter(row.status for row in run.tasks.values()))


def create_app(*, config: Path = ROOT / "config.json", env_file: Path = ROOT.parent / ".env",
               runs: Path = ROOT / "runs", poll_interval: float = 1, wait_timeout: float = 60,
               task_timeout: float = 660) -> FastAPI:
    fleet = Fleet.model_validate_json(config.read_bytes())
    active: Run | None = None
    worker: asyncio.Task | None = None
    try:
        model = ModelConfig.load(env_file)
    except ValueError as exc:
        log.warning("中心模型未配置或配置无效 %s", exc)
        model = None

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
            app.state.agents = connect(fleet, client, config.resolve().parent)
            try:
                yield
            finally:
                if worker is not None:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                if active is not None:  # cancelled before the coroutine started
                    interrupt(active)
                    active.save(runs)

    app = FastAPI(title="Central Planning Agent", lifespan=lifespan)

    async def process(run: Run):
        nonlocal active
        try:
            agents = app.state.agents
            scene, snapshot = await observe(fleet, agents)
            run.session = scene.session
            dag = await generate(run.instruction, scene, fleet, snapshot, model)
            if run.plan_only:
                run.plan = dag.plan
                run.status, run.ended_at = "planned", now()
            else:
                await execute(dag, agents, run, poll_interval=poll_interval,
                              wait_timeout=wait_timeout, task_timeout=task_timeout,
                              on_change=lambda current: current.save(runs))
        except asyncio.CancelledError:
            interrupt(run)
            raise
        except Exception as exc:
            if run.status == "running":
                interrupt(run)
            else:
                run.status, run.ended_at = "failed", now()
                if isinstance(exc, ValidationError):
                    run.error = "规划数据校验失败 " + exc.errors(include_input=False)[0]["msg"]
                elif isinstance(exc, ValueError):
                    run.error = str(exc)[:512]
                else:
                    run.error = f"中心规划失败，请检查场景和模型服务（{type(exc).__name__}）"
            log.warning("任务 %s 处理失败 %s", run.id, run.error)
        finally:
            try:
                run.save(runs)
            except OSError:
                log.exception("任务 %s 无法归档", run.id)
            active = None

    @app.get("/health")
    async def health():
        return {"ok": True, "configured": model is not None, "busy": active is not None,
                "active_task_id": active.id if active else None}

    @app.post("/tasks", status_code=202)
    async def submit(body: Submission, response: Response):
        """提交自然语言指令。plan_only 为 true 时仅生成并校验计划。"""
        nonlocal active, worker
        if model is None:
            raise HTTPException(503, "请配置中心模型 PLANNER_BASE_URL 和 PLANNER_MODEL 后重启服务")
        # No await between checking and reserving the one fleet-wide slot.
        if active is not None:
            raise HTTPException(409, {"message": "中心任务尚未结束", "active_task_id": active.id})
        run = Run(instruction=body.task, plan_only=body.plan_only)
        try:
            run.save(runs)
        except OSError as exc:
            raise HTTPException(503, "无法创建中心任务记录") from exc
        active = run
        worker = asyncio.create_task(process(run), name="planner-" + run.id)
        response.headers["Location"] = "/tasks/" + run.id
        return {"id": run.id, "status": run.status, "plan_only": run.plan_only, "started_at": run.started_at}

    @app.get("/tasks/{task_id}")
    async def task_status(task_id: str, response: Response) -> Run:
        """按中心任务 ID 查询计划、子任务进度和验收结果。"""
        response.headers["Cache-Control"] = "no-store"
        if active is not None and active.id == task_id:
            return active
        if not re.fullmatch("[0-9a-f]{32}", task_id):
            raise HTTPException(404, "找不到中心任务")
        try:
            saved = Run.model_validate_json((runs / (task_id + ".json")).read_bytes())
        except FileNotFoundError as exc:
            raise HTTPException(404, "找不到中心任务") from exc
        except (OSError, ValidationError) as exc:
            raise HTTPException(503, "无法读取中心任务记录") from exc
        if saved.status in {"planning", "running"}:
            interrupt(saved, stale=True)  # No reliable end time after an unclean exit.
        return saved

    return app
