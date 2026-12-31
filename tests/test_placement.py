"""Handoff outcomes must be true in the simulator before the next worker starts."""
import asyncio
from copy import deepcopy
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from behavior_runtime.placement import PlacementCheck, validate_placements
from behavior_runtime.runtime import Runtime
from behavior_runtime.store import Store
from central_planner.models import Plan
from central_planner.scheduler import execute


def delivery(key, actor, station, *parents):
    return {"id": key, "robot_id": actor, "description": "deliver", "depends_on": list(parents),
            "placement": {"object": "vase", "target": station}}


def action(emit, placement, status="succeeded"):
    emit({"event": "tool_call", "step": 1, "tool": "place_on", "arguments": placement})
    emit({"event": "tool_result", "step": 1, "tool": "place_on", "action_id": "unique", "status": status})


class Scene:
    def __init__(self):
        self.robots = {
            "fixed": {"type": "arm", "workspace": {"reachable_surfaces": ["source", "shared"]}},
            "mobile": {"type": "wheels", "workspace": {"reachable_surfaces": ["shared", "goal"]}},
        }
        self.profiles = {"arm": {"skills": {"place_on", "retract"}}, "wheels": {"skills": {"place_on"}}}
        self.objects = {"vase": {"roles": ["graspable"], "max_tilt_deg": 12},
                        "shared": {"roles": ["surface"], "placement_radius_m": .06},
                        "source": {"roles": ["surface"]}, "goal": {"roles": ["surface"]}}

    def by_role(self, role):
        return [name for name, data in self.objects.items() if role in data["roles"]]


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scene = Scene()
        self.first = delivery("a", "fixed", "shared")
        self.second = delivery("b", "mobile", "goal", "a")
        self.plan = Plan.model_validate({"tasks": [self.second, self.first]})
        self.item = {"id": "vase", "held_by": None, "on": ["shared"], "aabb_center_m": [0, 0, .6],
                     "orientation_xyzw": [0, 0, 0, 1], "angular_velocity_rad_s": [0, 0, 0],
                     "linear_velocity_m_s": [0, 0, 0]}
        self.state = {"ready": True, "session": "trial", "tick": 0, "reset_count": 0,
                      "robots": {"fixed": {"busy": False, "retracted": True}, "mobile": {"busy": False}},
                      "objects": [self.item, {"id": "shared", "position_m": [0, 0, .5]},
                                  {"id": "goal", "position_m": [1, 0, .5]}]}
        self.task = dict(self.first, task_id="uid", session="trial")
        self.ok = {"status": "succeeded", "success": True, "task_id": "uid", "summary": "placed"}
        self.events = []

    async def snapshot(self):
        self.state["tick"] += 6
        return deepcopy(self.state)

    def test_validate_before_moving_either_robot(self):
        initial = {"objects": [{"id": "vase", "on": ["source"]}]}
        validate_placements(self.scene, self.plan, initial)
        for jobs in ([self.first, dict(self.second, depends_on=[])],
                     [{"id": "a", "robot_id": "fixed", "description": "inspect"}, self.second],
                     [delivery("a", "fixed", "goal")], [delivery("b", "mobile", "goal")],
                     [delivery("a", "fixed", "vase")], [delivery("a", "fixed", "missing")],
                     [delivery("a", "fixed", "source"), self.second]):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                validate_placements(self.scene, Plan.model_validate({"tasks": jobs}), initial)

    async def test_report_without_matching_action_is_rejected_but_observe_is_unchanged(self):
        snap = AsyncMock()
        for call in (None, {"object": "vase", "target": "other"}):
            check = PlacementCheck(self.scene, self.task)
            if call:
                action(check.observe, call)
            result = await check.verify(self.ok, snap, threading.Event(), self.events.append)
            self.assertEqual(result["status"], "failed")
        self.task.pop("placement")
        check = PlacementCheck(self.scene, self.task)
        self.assertEqual(await check.verify(self.ok, snap, threading.Event(), self.events.append), self.ok)
        snap.assert_not_awaited()
        action(check.observe, self.first["placement"])
        self.state["robots"]["fixed"]["retracted"] = False
        result = await check.verify(self.ok, self.snapshot, threading.Event(), self.events.append)
        self.assertIn("撤回", result["failure_reason"])

    async def test_contradictory_samples_override_success_report(self):
        for change in ({"on": []}, {"held_by": "fixed"}, {"orientation_xyzw": [1, 0, 0, 0]},
                       {"aabb_center_m": [.08, 0, .6]}, {"linear_velocity_m_s": [0, 0, .2]},
                       {"angular_velocity_rad_s": [.7, 0, 0]}):
            with self.subTest(change=change):
                self.state["objects"][0] = dict(self.item, **change)
                check = PlacementCheck(self.scene, self.task)
                action(check.observe, self.task["placement"])
                result = await check.verify(self.ok, self.snapshot, threading.Event(), self.events.append)
                self.assertFalse(result["success"])
                self.assertIn("放置校验失败", result["failure_reason"])

    async def test_stale_ticks_do_not_count_and_reset_fails(self):
        states = [dict(self.state, tick=i) for i in [1, 2, 2, 2, 3]]
        states.append(dict(self.state, tick=4, reset_count=1))
        check = PlacementCheck(self.scene, self.task)
        action(check.observe, self.task["placement"])
        result = await check.verify(self.ok, AsyncMock(side_effect=states), threading.Event(), self.events.append)
        self.assertIn("重置", result["failure_reason"])
        self.assertEqual([item["tick"] for item in check.samples], [2, 3])

    async def test_real_dispatch_blocks_successor_and_records_both_success_and_failure(self):
        def worker(task, stop, archive, emit):
            action(emit, task["placement"])
            if task["robot_id"] == "mobile":
                self.item.update(on=["goal"], aabb_center_m=[1, 0, .6])
            return dict(self.ok, task_id=task["task_id"])

        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            workers = {rid: SimpleNamespace(run=worker) for rid in self.scene.robots}
            rt = Runtime(self.scene, store, None, SimpleNamespace(api_key="", task_timeout=5), None, workers)
            rt.snapshot = self.snapshot
            try:
                for clear in (False, True):
                    self.state["robots"]["fixed"]["retracted"] = clear
                    run = dict(store.create("move", False), session="trial")
                    result = await execute(self.plan, lambda task, stop: rt._dispatch(run, task, stop),
                                           lambda *args: None, asyncio.Event())
                    events = [e for e in store.events(run["id"], 0, 100) if e["event"] == "placement_check"]
                    self.assertEqual(result["a"]["status"], "succeeded" if clear else "failed")
                    self.assertEqual(result["b"]["status"], "succeeded" if clear else "skipped")
                    self.assertEqual(len(events), 2 if clear else 1)
                    self.assertEqual(len(events[0]["samples"]), 3 if clear else 1)
                    self.assertEqual(events[0]["success"], clear)
            finally:
                await rt.close()
                store.close()
