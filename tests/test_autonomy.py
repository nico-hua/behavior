"""Online admission must not depend on a reference solution or one robot choreography."""
import asyncio
import unittest

from behavior_runtime.model_usage import attach_usage
from central_planner.models import Plan
from central_planner.scheduler import execute


def work(key, robot, **options):
    return dict(id=key, robot_id=robot, description="自主执行", **options)


class BaselineTests(unittest.IsolatedAsyncioTestCase):
    def test_only_four_subtask_fields_in_plan(self):
        plan = Plan(tasks=[work("transfer", "arm")])
        data = plan.model_dump()
        self.assertEqual(set(data), {"tasks"})
        self.assertEqual(set(data["tasks"][0]), {"id", "robot_id", "description", "depends_on"})
        with self.assertRaises(ValueError):
            Plan.model_validate(dict(data, goal_claims=[]))
        for extra in ({"goal": {"predicate":"holding", "object":"bottle"}}, {"required_skills":["pick"]},
                      {"when": {"node":"x", "reading":"red"}}, {"placement":{"object":"a", "target":"b"}},
                      {"context":{"object_ids":["bottle"]}}, {"context":{"hint":"先抓再放"}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                Plan(tasks=[work("transfer", "arm", **extra)])

    async def test_reading_same_object_does_not_reserve_it_or_change_precedence(self):
        seen = []
        both = asyncio.Event()
        async def dispatch(task, stop):
            self.assertNotIn("context", task)
            seen.append(task["description"])
            if len(seen) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 1)
            return dict(task_id=task["task_id"], success=True, status="succeeded")
        plan = Plan(tasks=[dict(work(rid, rid), description="观察桌面（desk）") for rid in ("a", "b")])
        rows = await execute(plan, dispatch, lambda *args: None, asyncio.Event())
        self.assertEqual(seen, ["观察桌面（desk）"] * 2)
        self.assertTrue(all(row["status"] == "succeeded" for row in rows.values()))

    async def test_unconfirmed_is_not_a_safety_timeout(self):
        async def dispatch(task, stop):
            return dict(task_id=task["task_id"], status="unconfirmed", success=False, failure_reason="遮挡")
        rows = await execute(Plan(tasks=[work("a","r1"),work("b","r2",depends_on=["a"])]),
                             dispatch, lambda *args: None, asyncio.Event())
        self.assertEqual((rows["a"]["status"], rows["b"]["status"]), ("unconfirmed","skipped"))

    def test_partial_tokens_and_duplicates(self):
        data = {"tasks": {}}
        base = dict(event="model_result", component="planner", duration_ms=5, status="succeeded")
        a = dict(base, call_id="1", total_tokens=42)
        attach_usage(data, [a, a, dict(base, call_id="2", status="failed")])
        total = data["model_usage"]["total"]
        self.assertEqual((total["calls"], total["total_tokens"], total["coverage"]), (2,42,.5))
        self.assertIsNone(total["complete_total_tokens"])
