import json
import tempfile
import unittest
from pathlib import Path

import httpx

from central_planner.adapters import Busy, states
from central_planner.adapters.stretch import StretchAdapter
from central_planner.dag import DAG
from central_planner.models import Fleet, LocalResult, Node, Plan
from central_planner.scheduler import execute
from .fixtures import node


ROOT = Path(__file__).resolve().parents[1]
TASK, ACTION = "1" * 32, "2" * 32


def item(key, category, lower, upper, target=True):
    return {"id": key, "category": category, "skill_target": target, "color": None,
            "position_m": [(a + b) / 2 for a, b in zip(lower, upper)],
            "orientation_xyzw": [0, 0, 0, 1], "aabb_m": {"min": lower, "max": upper}}


def move():
    return node(subject="can", target="trash_bin") | {
        "description": "把易拉罐放入垃圾桶", "required_skills": ["navigate", "pick", "place_in"],
        "expected": {"kind": "inside", "description": "易拉罐在桶中",
                     "subject": "can", "target": "trash_bin"},
    }


class StretchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Fleet.model_validate_json((ROOT / "config.json").read_text(encoding="utf-8"))
        self.robot = self.config.robots[0]
        self.robot.evidence_dir = self.tmp.name
        self.requests = []
        self.code = 202
        self.rows = {
            "/status": {"ready": True, "busy": False, "state": {"session": "s"}},
            "/agent/health": {"ok": True, "configured": True, "busy": False},
            "/robot/pose": {"session": "s", "position_m": [1, 2, 0], "yaw_rad": .25},
            "/scene/objects": {"session": "s", "objects": [
                item("floor", "floor", [0, 0, 0], [5, 5, .01], False),
                item("blue_table", "table", [0, 0, 0], [1, 1, .5]),
                item("can", "can_of_soda", [.4, .4, .501], [.6, .6, .6]),
                item("trash_bin", "trash_can", [2, 0, 0], [3, 1, .4]),
                item("water_bottle", "bottle_of_water", [2.25, .1, .02], [2.4, .3, .3]),
            ]},
            "/tasks": {"id": TASK, "status": "queued"},
            "/tasks/" + TASK: {"id": TASK, "status": "succeeded", "answer": "放好了", "error": None,
                               "steps": [{"event": "tool_result", "action_id": ACTION, "status": "succeeded"}]},
        }

        def handler(request):
            self.requests.append(request)
            path = request.url.path
            return httpx.Response(self.code if path == "/tasks" else 200, json=self.rows[path])

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(self.client.aclose)
        self.agent = StretchAdapter(self.robot, self.client)

    def evidence(self, *, held=False, inside=True, session="s", action=ACTION):
        log = Path(self.tmp.name) / TASK / "robot_actions.jsonl"
        log.parent.mkdir(exist_ok=True)
        entry = {"session": session, "action": {"id": action, "result": {"skill_id": "k"}},
                 "physical_checks": [{"skill_id": "k", "after": {"objects": {
                     "can": {"held": held, "on_tables": [], "inside_trash_bin": inside}}}}]}
        log.write_text(json.dumps(entry) + "\n", encoding="utf-8")

    async def test_scene_drops_background_and_distinguishes_geometric_hints(self):
        data = await self.agent.scene()
        self.assertNotIn("floor", data.objects)
        self.assertEqual(data.objects["can"].estimated_relations["on"], ["blue_table"])
        self.assertEqual(data.objects["water_bottle"].estimated_relations["inside"], ["trash_bin"])
        self.assertNotIn("aabb_m", data.model_dump_json())

    async def test_health_considers_agent_and_simulator_and_rejects_stale_pose(self):
        self.assertEqual((await self.agent.state()).position_m, [1, 2, 0])
        for path in ("/status", "/agent/health"):
            self.rows[path]["busy"] = True
            self.assertTrue((await self.agent.state()).busy)
            self.rows[path]["busy"] = False
        self.rows["/agent/health"]["configured"] = False
        self.assertFalse((await self.agent.state()).online)
        self.rows["/agent/health"]["configured"] = True
        self.rows["/robot/pose"]["session"] = "new"
        self.assertFalse((await states({"a": self.agent}))["a"].online)

    async def test_success_requires_matched_task_session_skill_and_released_object(self):
        plan = Plan.model_validate({"tasks": [move()]})
        dag = DAG(plan, await self.agent.scene(), self.config)
        for evidence, status in [(None, "unverified"), ({"session": "other"}, "unverified"),
                                 ({"action": "other"}, "unverified"), ({"held": True}, "failed"),
                                 ({"inside": False}, "failed"), ({}, "succeeded")]:
            if evidence is not None:
                self.evidence(**evidence)
            run = await execute(dag, {self.robot.id: self.agent}, "收拾易拉罐")
            self.assertEqual(run.tasks["a"].status, status)
            self.assertEqual(run.tasks["a"].local_id, TASK)
            self.assertEqual(run.tasks["a"].local_status, "succeeded")
        submissions = [r for r in self.requests if r.method == "POST"]
        self.assertEqual(len(submissions), 6)
        self.assertTrue(all(r.url.path == "/tasks" and json.loads(r.content) == {"task": "把易拉罐放入垃圾桶"}
                            for r in submissions))

    async def test_successful_report_carries_no_physical_certification(self):
        ask = Node.model_validate({"id": "report", "description": "查看桌面", "required_skills": ["observe"],
                                   "depends_on": [], "resources": [], "objects": ["blue_table"],
                                   "expected": {"description": "报告桌面情况", "kind": "report"}})
        result = LocalResult(status="succeeded", answer="看到了蓝桌", steps=[
            {"event": "observation", "session": "s", "head": {"sample_id": 1}}])
        self.assertEqual((await self.agent.verify(ask, TASK, result, "s")).status, "reported")

    async def test_busy_id_mismatch_and_invalid_ack_are_distinct(self):
        self.code = 409
        with self.assertRaises(Busy):
            await self.agent.submit(Node.model_validate(move()))
        self.code = 202
        self.rows["/tasks"]["id"] = "../other"
        with self.assertRaises(ValueError):
            await self.agent.submit(Node.model_validate(move()))
        self.rows["/tasks/" + TASK]["id"] = "9" * 32
        with self.assertRaises(ValueError):
            await self.agent.poll(TASK)

    async def test_transient_read_failure_retries_only_the_known_local_id(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            if len(paths) == 1:
                return httpx.Response(502)
            return httpx.Response(200, json=self.rows["/tasks/" + TASK])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await StretchAdapter(self.robot, client).poll(TASK)
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(paths, ["/tasks/" + TASK, "/tasks/" + TASK])

    async def test_interrupted_agent_can_leave_a_physical_action_running(self):
        self.rows["/tasks/" + TASK].update(status="incomplete", error="unknown_action_result")
        result = await self.agent.poll(TASK)
        self.assertTrue(result.execution_uncertain)

    async def test_real_example_and_on_table_physical_evidence(self):
        plan = Plan.model_validate_json((ROOT / "examples/stretch.json").read_bytes())
        DAG(plan, await self.agent.scene(), self.config)
        request = node(subject="water_bottle", target="blue_table") | {
            "required_skills": ["navigate", "pick", "place_on"]}
        self.evidence()
        log = Path(self.tmp.name) / TASK / "robot_actions.jsonl"
        entry = json.loads(log.read_text(encoding="utf-8"))
        sample = entry["physical_checks"][0]["after"]["objects"]
        sample["water_bottle"] = {"held": False, "on_tables": ["blue_table"]}
        log.write_text(json.dumps(entry), encoding="utf-8")
        result = await self.agent.poll(TASK)
        verdict = await self.agent.verify(Node.model_validate(request), TASK, result, "s")
        self.assertEqual(verdict.status, "verified")
