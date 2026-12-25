"""Command line entry point. JSON goes to stdout, progress to stderr."""
import argparse
import asyncio
import math
from pathlib import Path
import sys

import httpx

from .adapters.registry import connect
from .dag import DAG
from .models import Fleet, Plan
from .planner import ModelConfig, generate, observe
from .scheduler import Run, execute

ROOT = Path(__file__).resolve().parent


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("时间必须为正数")
    return number


def parse(argv):
    parser = argparse.ArgumentParser(description="多机器人中心规划与调度")
    modes = parser.add_subparsers(dest="mode", required=True)
    for name, help_text in (("plan", "只展示并保存通过校验的 DAG"),
                            ("run", "执行自然语言任务或已有计划"), ("demo", "离线双机器人演示"),
                            ("serve", "启动中心规划 HTTP 服务")):
        cmd = modes.add_parser(name, help=help_text)
        if name in ("plan", "run"):
            cmd.add_argument("instruction", nargs="?")
            cmd.add_argument("--plan-file", type=Path, help="读取已有计划，跳过模型调用")
        if name == "serve":
            cmd.add_argument("--host", default="127.0.0.1")
            cmd.add_argument("--port", type=int, default=18080)
        if name != "demo":
            cmd.add_argument("--config", type=Path, default=ROOT / "config.json")
            cmd.add_argument("--env-file", type=Path, default=ROOT.parent / ".env")
        if name == "plan":
            cmd.add_argument("--output", type=Path, help="保存已校验的计划")
        else:
            cmd.add_argument("--poll", type=positive, default=.05 if name == "demo" else 1.)
            cmd.add_argument("--wait-timeout", type=positive, default=60.)
            cmd.add_argument("--task-timeout", type=positive, default=660.)
            cmd.add_argument("--runs", type=Path, default=ROOT / "runs")
    args = parser.parse_args(argv)
    if args.mode == "demo":
        args.config = ROOT / "examples/simulated.json"
        args.plan_file = ROOT / "examples/demo.json"
        args.instruction = "把易拉罐放到托盘，水瓶放进回收桶，最后报告两者位置"
    elif args.mode == "serve":
        if not 1 <= args.port <= 65535:
            parser.error("端口范围为 1 到 65535")
    elif bool(args.instruction) == bool(args.plan_file):
        parser.error("自然语言任务和 --plan-file 必须且只能提供一项")
    return args


def save(directory: Path, run: Run):
    run.save(directory)
    print(run.id, *[f"{k}@{r.robot_id or '-'}={r.status}/{r.local_status or '-'}"
                    for k, r in run.tasks.items()], file=sys.stderr)


async def command(args):
    fleet = Fleet.model_validate_json(args.config.read_bytes())
    if not args.plan_file:
        model = ModelConfig.load(args.env_file)
    async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
        agents = connect(fleet, client, args.config.resolve().parent)
        scene, snapshot = await observe(fleet, agents)
        for key, state in snapshot.items():
            if not state.online:
                print(f"{key} 不可用 {state.reason or ''}", file=sys.stderr)
        if args.plan_file:
            plan = Plan.model_validate_json(args.plan_file.read_bytes())
            dag = DAG(plan, scene, fleet)
        else:
            dag = await generate(args.instruction, scene, fleet, snapshot, model)
        if args.mode == "plan":
            result = dag.plan.model_dump_json(indent=2, exclude_none=True)
            if args.output:
                args.output.write_text(result + "\n", encoding="utf-8")
            print(result)
            return 0

        run = await execute(dag, agents, args.instruction or f"执行计划 {args.plan_file.name}",
                            poll_interval=args.poll, wait_timeout=args.wait_timeout,
                            task_timeout=args.task_timeout, on_change=lambda r: save(args.runs, r))
        print(run.model_dump_json(indent=2))
        return 0 if run.status == "succeeded" else 1


def main(argv=None):
    args = parse(argv)
    try:
        if args.mode == "serve":
            import uvicorn
            from .api import create_app

            app = create_app(config=args.config, env_file=args.env_file, runs=args.runs,
                             poll_interval=args.poll, wait_timeout=args.wait_timeout,
                             task_timeout=args.task_timeout)
            uvicorn.run(app, host=args.host, port=args.port, workers=1)
            return 0
        return asyncio.run(command(args))
    except (ValueError, OSError, httpx.HTTPError, KeyError, TypeError) as exc:
        print(f"规划或执行错误 {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
