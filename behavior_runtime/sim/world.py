"""Single simulation clock and per-action evidence for a shared robot fleet."""
import json
import logging
import math
import threading
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

from .robot_api import _SKILL_TERMINALS, _utc
from .executor import RobotSkillExecutor


def append_record(path, data):
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


@dataclass
class _Action:
    row: dict
    directory: Path
    context: dict
    commands: object
    before: dict
    observation: dict | None = None


class JointSimulation:
    """Only the Kit thread calls tick. One yield per active robot, one step per world."""

    def __init__(self, env, adapters, api, directory, measure, frequency=30):
        self.env = env
        self.adapters = adapters
        self.api = api
        self.directory = Path(directory)
        self.measure = measure
        self.frequency = frequency
        self.running = {}
        self.steps = 0

    def step(self, commands):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Only the simulator main thread may advance physics")
        self.env.step(commands)
        self.steps += 1

    def idle(self):
        self.step({rid: adapter.command() for rid, adapter in self.adapters.items()})

    def snapshot(self):
        return {"tick": self.steps, "objects": {obj["id"]: obj for obj in self.measure()}}

    def _begin(self, rid, row):
        request = row["request"].copy()
        context = dict(request.pop("context"), robot_id=rid, action_id=row["id"])
        directory = self.directory / "tasks" / context["task_id"]
        adapter = self.adapters[rid]
        executor = RobotSkillExecutor(adapter, directory / "skill_events.jsonl", event_context=context,
                                      timeout_s=180, max_steps=getattr(adapter, "max_skill_steps", 600),
                                      cancel_requested=self.api.robot(rid).action_cancel_requested)
        return _Action(row, directory, context, executor.control_steps(request), self.snapshot())

    def _finish(self, rid, job, result):
        row = job.row
        status = _SKILL_TERMINALS[result["status"]]
        error = None
        if status in ("failed", "timed_out"):
            error = {"type": result["error_type"], "message": result["error_message"]}
        row.update(status=status, error=error, result=result, ended_at=_utc())
        check = {**job.context, "time": row["ended_at"], "skill_id": result["skill_id"],
                 "request": row["request"], "status": result["status"],
                 "before": job.before, "after": self.snapshot()}
        append_record(job.directory / "physical_checks.jsonl", check)
        append_record(job.directory / "robot_actions.jsonl",
                      {**job.context, "action": row, "physical_checks": [check]})
        self.api.finish(rid, row, objects=check["after"]["objects"],
                        position=self.adapters[rid].base_pose()[0])
        del self.running[rid]
        self.adapters[rid].phase = None

    def _fail(self, rid, row, exc):
        job = self.running.pop(rid, None)
        if job:
            try:
                job.commands.close()
            except Exception:
                logging.exception("Could not close interrupted skill %s", row["id"])
        self.adapters[rid].phase = None
        row.update(status="failed", ended_at=_utc(),
                   error={"type": type(exc).__name__, "message": str(exc)}, result=None)
        context = row["request"]["context"]
        try:
            directory = self.directory / "tasks" / context["task_id"]
            directory.mkdir(parents=True, exist_ok=True)
            append_record(directory / "robot_actions.jsonl",
                          {**context, "robot_id": rid, "action_id": row["id"], "action": row,
                           "physical_checks": [], "tick": self.steps})
        except OSError:
            logging.exception("Cannot persist failed action %s", row["id"])
        self.api.finish(rid, row)

    def abort(self, exc):
        """An interrupted world cannot safely admit further actions."""
        self.api.invalidate()
        for rid, job in list(self.running.items()):
            self._fail(rid, job.row, exc)

    def _prepare(self, rid, adapter):
        if rid not in self.running:
            row = self.api.begin(rid)
            if row is None:
                return adapter.command()
            try:
                self.running[rid] = self._begin(rid, row)
            except Exception as exc:
                self._fail(rid, row, exc)
                return adapter.command()
        job = self.running[rid]
        try:
            try:
                command = job.commands.send(job.observation)
            except StopIteration as done:
                self._finish(rid, job, done.value)
                if job.row["status"] in ("failed", "timed_out"):
                    return adapter.hold_command()
                return adapter.command()
            return adapter.hold_command() if command is None else command
        except Exception as exc:
            self._fail(rid, job.row, exc)
            return adapter.hold_command()

    def _brake_nearby(self, commands):
        """Brake approaching mobile bases. Fixed robots still act as obstacles."""
        if len(self.adapters) < 2:
            return set()
        poses = {k: a.base_pose() for k, a in self.adapters.items()}
        blocked = set()
        for left, right in combinations(self.adapters, 2):
            x, y = (poses[left][0][i] - poses[right][0][i] for i in (0, 1))
            if math.hypot(x, y) >= .65:
                continue
            for rid, sign in ((left, 1), (right, -1)):
                velocity = getattr(self.adapters[rid], "base_velocity_xy", None)
                if rid not in self.running or velocity is None:
                    continue
                vx, vy = velocity(poses[rid][1])
                if sign * (x * vx + y * vy) < 0:
                    blocked.add(rid)
        for rid in blocked:
            commands[rid] = self.adapters[rid].hold_command()
        return blocked

    def tick(self):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Only the simulator main thread may prepare actions")
        try:
            commands = {rid: self._prepare(rid, a) for rid, a in self.adapters.items()}
            blocked = self._brake_nearby(commands)
            self.step(commands)
        except Exception as exc:
            self.abort(exc)
            raise
        for rid, job in list(self.running.items()):
            adapter = self.adapters[rid]
            try:
                job.observation = adapter.after_step()
                xyz, yaw = adapter.base_pose()
                append_record(job.directory / "trajectory.jsonl",
                              {**job.context, "tick": self.steps, "sim_time_s": self.steps / self.frequency,
                               "time": _utc(), "skill_id": adapter.current_skill_id,
                               "skill": adapter.current_skill, "position_m": list(map(float, xyz)),
                               "yaw_rad": yaw, **job.observation,
                               "safety_stop": "robot_proximity" if rid in blocked else None})
                if rid in blocked:
                    try:
                        job.commands.throw(RuntimeError("Approach blocked by another robot"))
                    except StopIteration as done:
                        self._finish(rid, job, done.value)
            except Exception as exc:
                self._fail(rid, job.row, exc)
                adapter.hold_command()
