"""Contract tests for a fleet plan with model-selected robot instances."""
import asyncio
import json
from pathlib import Path
import unittest

import httpx

from central_planner.models import Plan
from central_planner.planner import Planner
from central_planner.scheduler import execute


def node(key, robot="r1", *parents):
    return {"id": key, "robot_id": robot, "description": f"观察 {key}", "depends_on": list(parents)}


class PlanTests(unittest.TestCase):
    def test_forward_references_and_omitted_root_dependencies(self):
        plan = Plan.model_validate_json(json.dumps({"tasks": [
            node("join", "r1", "a", "b"), node("b", "r2"),
            {"id": "a", "robot_id": "r1", "description": "观察 a"},
        ]}))
        plan.validate_for({"r1", "r2"})
        self.assertEqual(plan.tasks[-1].depends_on, [])
        with self.assertRaisesRegex(ValueError, "r2"):
            plan.validate_for({"r1"})

    def test_reject_invalid_task_or_graph_before_dispatch(self):
        for tasks in (
            [], [node("a"), node("a", "r2")], [node("a", "r1", "a")],
            [node("a", "r1", "b"), node("b", "r2", "a")],
            [node("a", "r1", "missing")], [node("a"), node("b", "r2", "a", "a")],
            [node("../outside")], [node("a") | {"description": "  "}],
            [node("a") | {"task_id": "invented"}], [{"id": "a", "description": "观察"}],
        ):
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                Plan.model_validate({"tasks": tasks})


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = {
            "scene": {"id": "lab", "description": "实验室", "objects": [{"id": "a", "on": "bench"}]},
            "robots": [{"id": "r1", "type": "arm", "description": "机械臂", "state": {"holding": None}}],
            "robot_types": {"arm": {"description": "固定臂", "skills": ["look"], "limitations": ["固定"]}},
        }
        self.records, self.requests = [], []

    async def generate(self, data, *, finish_reason="stop", api_key="", json_mode=False, status=200):
        def respond(request):
            self.requests.append(request)
            message = {"role": "assistant", "content": data if isinstance(data, str) else json.dumps(data)}
            return httpx.Response(status, json={"choices": [{"finish_reason": finish_reason, "message": message}]})

        client = Planner("http://model/v1/", "central", api_key, json_mode=json_mode,
                         transport=httpx.MockTransport(respond))
        return await client.generate("观察实验室", self.context, lambda kind, data: self.records.append((kind, data)))

    async def test_real_prompt_contains_scene_instances_and_each_types_skills(self):
        plan = await self.generate({"tasks": [node("a")]}, api_key="local-secret", json_mode=True)
        self.assertEqual(plan.tasks[0].robot_id, "r1")
        request, = self.requests
        self.assertEqual(str(request.url), "http://model/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer local-secret")
        payload = json.loads(request.content)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        system, user = payload["messages"]
        self.assertEqual(system["role"], "system")
        prompt = Path(__file__).resolve().parents[1] / "central_planner/prompts/system.md"
        self.assertEqual(system["content"], prompt.read_text(encoding="utf-8"))
        self.assertIn("robot_id", system["content"])
        self.assertEqual(json.loads(user["content"]), self.context | {"instruction": "观察实验室"})
        self.assertEqual(self.records[0], ("prompt", payload))
        self.assertEqual(self.records[1][0], "model_response")
        self.assertNotIn("local-secret", str(self.records))

    async def test_object_mentions_never_block_or_rewrite_a_valid_dag(self):
        self.context["scene"]["objects"] = [
            {"name":"高架", "id":"shelf"}, {"name":"高架背板", "id":"back"},
            {"name":"水瓶", "id":"bottle"}, {"name":"水瓶", "id":"other_bottle"}]
        good = "查看高架背板（back）、高架（shelf）和水瓶(bottle)，汇报水瓶（bottle）的位置。"
        plan = await self.generate({"tasks":[dict(node("x"), description=good)]})
        self.assertEqual(plan.tasks[0].description, good)
        for text in ("观察高架", "观察 bottle", "观察高架（back）", "观察水瓶（missing）", "查看水瓶（bottle）后移动水瓶",
                     "观察高架（shelf）上的水瓶", "观察不存在的物件（missing_id）"):
            with self.subTest(text=text):
                draft = {"tasks": [dict(node("x"), description=text)]}
                plan = await self.generate(draft)
                self.assertEqual(plan.model_dump(), draft)

    async def test_invalid_model_output_is_archived_then_rejected(self):
        for data, finish in (({"tasks": [node("a", "r2")]}, "stop"),
                             ({"tasks": [node("a")]}, "length"), ("not json", "stop")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                await self.generate(data, finish_reason=finish)
            self.assertIn("choices", self.records[-1][1])
            self.assertNotIn("authorization", self.requests[-1].headers)
            self.assertNotIn("response_format", json.loads(self.requests[-1].content))

    async def test_infeasible_reason_reaches_caller(self):
        with self.assertRaisesRegex(ValueError, "^无法规划.*没有移动底盘") as caught:
            await self.generate({"tasks": [], "reason": "没有移动底盘"})
        self.assertNotIn("input_value", str(caught.exception))

    async def test_no_retry_on_http_error(self):
        with self.assertRaisesRegex(ValueError, "503"):
            await self.generate({}, status=503)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.records[-1][1]["status_code"], 503)

    async def test_transport_and_response_failures_are_recorded_without_credentials(self):
        for error in ("timeout", "invalid_json", "invalid_choices"):
            def respond(request):
                if error == "timeout":
                    raise httpx.ReadTimeout("secret")
                return httpx.Response(200, content=b"broken" if error == "invalid_json" else b'{"choices":[]}')

            client = Planner("http://model/v1", "central", "secret", transport=httpx.MockTransport(respond))
            self.records.clear()
            with self.subTest(error=error), self.assertRaises(ValueError) as caught:
                await client.generate("观察", self.context, lambda k, v: self.records.append((k, v)))
            self.assertEqual(self.records[-1][0], "model_response")
            self.assertNotIn("secret", str(caught.exception) + str(self.records))

    def test_reject_unsafe_or_misconfigured_endpoint(self):
        for url in ("", "file:///etc", "http://user:token@host", "http://host/?key=token",
                    "http://host/v1/chat/completions/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Planner(url, "central", "")


def report(task, status="succeeded", reason=None):
    return {"task_id": task["task_id"], "status": status, "success": status == "succeeded",
            "summary": f"完成 {task['node_id']}", "failure_reason": reason}


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cancel = asyncio.Event()
        self.changes = []
        self.started = asyncio.Queue()

    def start(self, nodes, dispatch):
        plan = Plan.model_validate({"tasks": nodes})
        return asyncio.create_task(execute(plan, dispatch, lambda k, row: self.changes.append((k, row)),
                                           self.cancel))

    async def next_task(self):
        return await asyncio.wait_for(self.started.get(), 2)

    async def test_queued_same_robot_is_not_dropped_and_join_receives_parent_summaries(self):
        gates = {k: asyncio.Event() for k in ("left", "right", "one_more", "join")}

        async def dispatch(task, stop):
            self.started.put_nowait(task)
            await asyncio.wait_for(gates[task["node_id"]].wait(), 3)
            return report(task)

        work = self.start([
            node("join", "r1", "right", "one_more"), node("left"), node("one_more"), node("right", "r2"),
        ], dispatch)
        first, second = await self.next_task(), await self.next_task()
        self.assertEqual({first["node_id"], second["node_id"]}, {"left", "right"})
        gates["left"].set()
        third = await self.next_task()
        self.assertEqual((third["robot_id"], third["node_id"]), ("r1", "one_more"))
        gates["one_more"].set()
        gates["right"].set()
        last = await self.next_task()
        self.assertEqual(last["node_id"], "join")
        self.assertEqual({k: v["summary"] for k, v in last["dependency_results"].items()},
                         {"right": "完成 right", "one_more": "完成 one_more"})
        gates["join"].set()
        rows = await asyncio.wait_for(work, 2)
        self.assertEqual(len({row["task_id"] for row in rows.values()}), 4)
        for key, row in rows.items():
            history = [r for k, r in self.changes if k == key]
            self.assertEqual([r["status"] for r in history], ["pending", "running", "succeeded"])
            self.assertEqual({r["task_id"] for r in history}, {row["task_id"]})
            self.assertRegex(row["task_id"], r"^[a-f0-9]{32}$")
            self.assertLessEqual(row["started_at"], row["ended_at"])

    async def test_first_failure_stops_siblings_and_skips_independent_work(self):
        async def dispatch(task, stop):
            self.started.put_nowait(task)
            if task["node_id"] == "a":
                return report(task, "failed", "无法抓取")
            stopped = await asyncio.to_thread(stop.wait, 2)
            return report(task, "cancelled" if stopped else "unknown", "联停")

        rows = await self.start([node("a"), node("b", "r2"), node("c"), node("d", "r2", "a")], dispatch)
        self.assertEqual(self.started.qsize(), 2)
        self.assertEqual(rows["a"]["failure_reason"], "无法抓取")
        self.assertEqual({k: r["status"] for k, r in rows.items()},
                         {"a": "failed", "b": "cancelled", "c": "skipped", "d": "skipped"})

    async def test_stop_confirmation_is_persisted_while_another_worker_is_still_stopping(self):
        stopped, release = asyncio.Event(), asyncio.Event()

        async def dispatch(task, stop):
            if task["node_id"] == "a":
                return report(task, "failed", "失败")
            await asyncio.to_thread(stop.wait, 2)
            if task["node_id"] == "c":
                await asyncio.wait_for(release.wait(), 3)
            return report(task, "cancelled", "联停")

        def changed(key, row):
            if key == "b" and row["status"] == "cancelled":
                stopped.set()

        plan = Plan.model_validate({"tasks": [node("a"), node("b", "r2"), node("c", "r3")]})
        work = asyncio.create_task(execute(plan, dispatch, changed, self.cancel))
        try:
            await asyncio.wait_for(stopped.wait(), 1)
            self.assertFalse(work.done())
        finally:
            release.set()
            await work

    async def test_same_batch_failure_prevents_successor_from_starting(self):
        async def dispatch(task, stop):
            self.started.put_nowait(task)
            return report(task, "failed", "未找到目标") if task["node_id"] == "b" else report(task)

        rows = await self.start([node("a"), node("b", "r2"), node("after_a", "r1", "a")], dispatch)
        self.assertEqual(self.started.qsize(), 2)
        self.assertEqual(rows["after_a"]["status"], "skipped")

    async def test_untrusted_completion_or_lost_worker_does_not_enable_successor(self):
        for invalid in ({"task_id": "wrong"}, {"success": 1}, {"success": False}, {"status": "running"},
                        {"status": "unknown", "success": False, "failure_reason": "失联"}, None):
            async def dispatch(task, stop):
                if invalid is None:
                    raise RuntimeError("disconnected")
                return report(task) | invalid

            with self.subTest(invalid=invalid):
                rows = await self.start([node("a"), node("b", "r1", "a")], dispatch)
                self.assertEqual(rows["a"]["status"], "unknown")
                self.assertTrue(rows["a"]["failure_reason"])
                self.assertEqual(rows["b"]["status"], "skipped")

    async def test_cancel_before_start_or_during_dispatch(self):
        async def dispatch(task, stop):
            self.started.put_nowait(task)
            stopped = await asyncio.to_thread(stop.wait, 2)
            return report(task, "cancelled" if stopped else "unknown", "用户取消")

        self.cancel.set()
        rows = await self.start([node("a")], dispatch)
        self.assertTrue(self.started.empty())
        self.assertEqual(rows["a"]["status"], "skipped")
        self.cancel.clear()
        work = self.start([node("b"), node("c")], dispatch)
        await self.next_task()
        self.cancel.set()
        rows = await asyncio.wait_for(work, 2)
        self.assertEqual((rows["b"]["status"], rows["c"]["status"]), ("cancelled", "skipped"))
