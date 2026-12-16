import asyncio
import unittest

from central_planner.adapters import Busy
from central_planner.dag import DAG
from central_planner.models import LocalResult, Plan, RobotState, Verification
from central_planner.scheduler import execute
from .fixtures import fleet, node, scene


class ControlledRobot:
    """Tasks only finish when released by the test."""

    def __init__(self, key, events):
        self.key = key
        self.events = events
        self.online = True
        self.busy = False
        self.error = None
        self.current = None

    async def state(self):
        return RobotState(online=self.online, busy=self.busy, session="room1")

    async def submit(self, task):
        if self.current:
            raise AssertionError("robot double booked")
        self.events.append((self.key, task.id))
        if self.error:
            raise self.error
        self.current = task.id
        return self.key + "-" + task.id

    async def poll(self, local_id):
        if local_id != self.key + "-" + self.current:
            raise AssertionError("wrong task")
        if self.current not in self.released:
            return LocalResult(status="running")
        result = self.released[self.current]
        self.current = None
        return result

    async def verify(self, task, local_id, result, session):
        return Verification(status="verified", detail="模拟状态检查通过")


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.released = {}
        self.agents = {key: ControlledRobot(key, self.events) for key in ("r1", "r2")}
        for agent in self.agents.values():
            agent.released = self.released
        self.cfg = fleet()
        self.history = []

    def start(self, *tasks, wait_timeout=1, task_timeout=2):
        dag = DAG(Plan.model_validate({"tasks": list(tasks)}), scene(), self.cfg)
        return asyncio.create_task(execute(
            dag, self.agents, "整理", poll_interval=.005, wait_timeout=wait_timeout,
            task_timeout=task_timeout, on_change=lambda r: self.history.append(r.model_dump())
        ))

    async def dispatched(self, count):
        async def check():
            while len(self.events) < count:
                await asyncio.sleep(.002)
        await asyncio.wait_for(check(), 1)

    def release(self, *ids):
        for key in ids:
            self.released[key] = LocalResult(status="succeeded", answer="完成")

    async def test_parallel_successor_starts_while_unrelated_task_is_running(self):
        run = self.start(node(), node("b", "y", "shelf"), node("c", deps=["a"]))
        await self.dispatched(2)
        self.assertEqual(self.events, [("r1", "a"), ("r2", "b")])
        self.release("a")
        await self.dispatched(3)
        self.assertEqual(self.events[-1], ("r1", "c"))
        self.release("c", "b")
        result = await run
        self.assertEqual(result.status, "succeeded")
        self.assertTrue(any(r["tasks"]["b"]["local_id"] == "r2-b" and
                            r["tasks"]["b"]["status"] == "running" for r in self.history))
        self.assertEqual(result.tasks["a"].robot_id, "r1")
        self.assertLessEqual(result.tasks["a"].ended_at, result.tasks["c"].started_at)
        self.assertLessEqual(result.tasks["c"].started_at, result.tasks["b"].ended_at)
        self.assertEqual(result.tasks["b"].answer, "完成")

    async def test_shared_facility_locked_even_when_two_robots_free(self):
        run = self.start(node(locks=["aisle"]), node("b", "y", "shelf", locks=["aisle"]))
        await self.dispatched(1)
        await asyncio.sleep(.03)
        self.assertEqual(self.events, [("r1", "a")])
        self.release("a", "b")
        result = await run
        self.assertEqual(result.status, "succeeded")
        self.assertLessEqual(result.tasks["a"].ended_at, result.tasks["b"].started_at)

    async def test_failure_blocks_descendants_and_releases_resources(self):
        self.released["a"] = LocalResult(status="failed", error="抓取失败")
        self.release("b", "e")
        result = await self.start(node(), node("b", "y", "shelf"),
                                  node("c", deps=["a"]), node("d", deps=["c"]), node("e"))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.tasks["a"].error, "抓取失败")
        self.assertEqual(result.tasks["b"].status, "succeeded")
        self.assertEqual(result.tasks["e"].status, "succeeded")
        self.assertEqual(result.tasks["c"].status, "blocked")
        self.assertEqual(result.tasks["d"].status, "blocked")
        self.assertIsNone(result.tasks["d"].robot_id)

    async def test_busy_and_offline_are_refreshed_and_single_worker_serializes(self):
        self.agents["r1"].online = False
        self.agents["r2"].busy = True
        run = self.start(node(), node("b", "y", "shelf"))
        await asyncio.sleep(.025)
        self.assertFalse(self.events)
        self.agents["r2"].busy = False
        await self.dispatched(1)
        self.assertEqual(self.events, [("r2", "a")])
        self.release("a", "b")
        result = await run
        self.assertEqual(self.events[-1], ("r2", "b"))
        self.assertLessEqual(result.tasks["a"].ended_at, result.tasks["b"].started_at)

    async def test_no_idle_candidate_has_a_bounded_wait(self):
        for robot in self.agents.values():
            robot.busy = True
        result = await asyncio.wait_for(self.start(node(), wait_timeout=.03), 1)
        self.assertEqual(result.tasks["a"].status, "failed")
        self.assertFalse(self.events)

    async def test_wait_limit_never_expires_behind_our_own_busy_robot(self):
        self.agents["r2"].online = False
        run = self.start(node(), node("b", "y", "shelf"), wait_timeout=.02)
        await self.dispatched(1)
        await asyncio.sleep(.065)
        self.release("a", "b")
        result = await run
        self.assertEqual(result.tasks["b"].status, "succeeded")

    async def test_dispatch_skips_lower_id_without_required_skills(self):
        self.cfg.models["operator"] = self.cfg.models["worker"].model_copy(deep=True)
        self.cfg.models["worker"].skills.pop("carry")
        self.cfg.models["worker"].outcomes.pop("on")
        self.cfg.robots[1].model = "operator"
        self.release("a")
        result = await self.start(node())
        self.assertEqual(result.tasks["a"].robot_id, "r2")

    async def test_known_incomplete_result_releases_worker_for_independent_tasks(self):
        self.cfg.robots.pop()
        self.agents.pop("r2")
        self.released["a"] = LocalResult(status="incomplete", error="max_steps")
        self.release("b")
        result = await self.start(node(), node("b", "y", "shelf"))
        self.assertEqual(result.tasks["a"].status, "failed")
        self.assertEqual(result.tasks["b"].status, "succeeded")

    async def test_rejection_can_be_rescheduled_but_missing_ack_cannot(self):
        self.agents["r1"].error = Busy()
        self.release("a")
        result = await self.start(node())
        self.assertEqual(result.tasks["a"].robot_id, "r2")
        self.assertEqual(result.status, "succeeded")
        self.agents["r1"].error = TimeoutError("lost acknowledgement")
        self.events.clear()
        self.release("b")
        result = await self.start(node(), node("b", "y", "shelf"), node("c"))
        self.assertEqual(self.events.count(("r1", "a")), 1)
        self.assertEqual(result.tasks["a"].status, "unknown")
        self.assertEqual(result.tasks["b"].status, "succeeded")
        self.assertEqual(result.tasks["c"].status, "blocked")
        self.assertEqual(len(self.events), 2)

    async def test_timeout_quarantines_hardware_and_locks_not_independent_work(self):
        self.release("b", "d")
        result = await self.start(node(), node("b", "y", "shelf"), node("c"),
                                  node("d", "z", "shelf", deps=["b"]), task_timeout=.04)
        self.assertEqual(result.tasks["a"].status, "unknown")
        self.assertEqual(result.tasks["a"].local_id, "r1-a")
        self.assertEqual(result.tasks["c"].status, "blocked")
        self.assertEqual(result.tasks["d"].status, "succeeded")

    async def test_unverified_or_contradicted_result_never_unblocks_a_dependency(self):
        for verification, status in [("unverified", "unverified"), ("contradicted", "failed")]:
            async def verify(*args):
                return Verification(status=verification, detail="证据不足或不符")
            self.agents["r1"].verify = verify
            self.release("a")
            result = await self.start(node(), node("b", deps=["a"]))
            self.assertEqual(result.tasks["a"].local_status, "succeeded")
            self.assertEqual(result.tasks["a"].status, status)
            self.assertEqual(result.tasks["b"].status, "blocked")
