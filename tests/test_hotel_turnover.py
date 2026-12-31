"""Check the hotel room layout and the two prerequisites for delivering water."""
import asyncio
import unittest
from unittest.mock import AsyncMock

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from behavior_runtime.placement import PlacementCheck, validate_placements
from central_planner.models import Plan
from central_planner.scheduler import execute


class HotelTurnoverTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = load_scene(ROOT / "configs/scenes/hotel_turnover.yaml")
        cls.plan = Plan.model_validate({"tasks": [
            {"id": "prepare", "robot_id": "franka_1", "description": "取瓶交接并撤臂",
             "placement": {"object": "water_bottle", "target": "handoff_table"}},
            {"id": "clear", "robot_id": "stretch_1", "description": "清理绿色桌",
             "placement": {"object": "can", "target": "return_table"}},
            {"id": "deliver", "robot_id": "stretch_1", "description": "接瓶送达绿色桌",
             "depends_on": ["prepare", "clear"],
             "placement": {"object": "water_bottle", "target": "destination_table"}},
        ]})

        cls.initial = {"objects": [{"id": key, "on": [cls.scene.objects[key]["initial_relations"]["on"]]}
                                   for key in cls.scene.by_role("graspable")]}

    def test_scene_supports_both_transfers(self):
        objects = self.scene.objects
        self.assertEqual({row["id"]: row["on"] for row in self.initial["objects"]},
                         {"water_bottle": ["high_shelf"], "can": ["destination_table"]})
        self.assertEqual(objects["water_bottle"]["max_tilt_deg"], 12)
        for key in ("handoff_table", "destination_table"):
            self.assertEqual(objects[key]["placement_radius_m"], .045)
            self.assertIn("single_slot", objects[key]["roles"])
        self.assertEqual(set(self.scene.by_role("navigation_station")),
                         {"handoff_table", "destination_table", "return_table"})
        self.plan.validate_for(set(self.scene.robots))
        validate_placements(self.scene, self.plan, self.initial)

    def test_delivery_requires_clear_even_when_it_uses_the_same_robot(self):
        data = self.plan.model_dump()
        data["tasks"][-1]["depends_on"] = ["prepare"]
        plan = Plan.model_validate(data)
        with self.assertRaises(ValueError):
            validate_placements(self.scene, plan, self.initial)

    def test_single_slot_uses_current_occupant_and_accepts_a_cleared_table(self):
        data = self.plan.model_dump()
        data["tasks"].pop(1)
        data["tasks"][-1]["depends_on"] = ["prepare"]
        plan = Plan.model_validate(data)
        with self.assertRaisesRegex(ValueError, "destination_table"):
            validate_placements(self.scene, plan, self.initial)
        cleared = {"objects": [{"id": "water_bottle", "on": ["high_shelf"]},
                               {"id": "can", "on": ["return_table"]}]}
        validate_placements(self.scene, plan, cleared)

    def test_unordered_writes_to_empty_handoff_are_invalid(self):
        data = self.plan.model_dump()
        data["tasks"].pop()
        data["tasks"][1]["placement"]["target"] = "handoff_table"
        with self.assertRaisesRegex(ValueError, "handoff_table"):
            validate_placements(self.scene, Plan.model_validate(data), self.initial)

    async def test_delivery_waits_for_either_slower_branch(self):
        for fast, slow in (("prepare", "clear"), ("clear", "prepare")):
            with self.subTest(slow=slow):
                first_done, changes = asyncio.Event(), []

                def changed(key, row):
                    changes.append((key, row["status"]))
                    if key == fast and row["status"] == "succeeded":
                        first_done.set()

                async def dispatch(task, stop):
                    if task["node_id"] == slow:
                        await asyncio.wait_for(first_done.wait(), 2)
                    return {"task_id": task["task_id"], "status": "succeeded", "success": True}

                rows = await execute(self.plan, dispatch, changed, asyncio.Event())
                self.assertEqual(rows["deliver"]["status"], "succeeded")
                self.assertLess(changes.index((slow, "running")), changes.index((fast, "succeeded")))
                self.assertLess(changes.index((slow, "succeeded")), changes.index(("deliver", "running")))

    async def test_off_center_handoff_blocks_delivery_despite_success_report(self):
        async def dispatch(task, stop):
            report = {"task_id": task["task_id"], "status": "succeeded", "success": True}
            if task["node_id"] != "prepare":
                return report
            check = PlacementCheck(self.scene, dict(task, session="trial"))
            check.observe({"event": "tool_call", "tool": "place_on", "step": 1, "arguments": task["placement"]})
            check.observe({"event": "tool_result", "tool": "place_on", "step": 1,
                           "status": "succeeded", "action_id": "handoff"})
            state = {"ready": True, "session": "trial", "reset_count": 0,
                     "robots": {"franka_1": {"busy": False, "retracted": True}},
                     "objects": [{"id": "handoff_table", "position_m": [0, 0, .255]},
                                 {"id": "water_bottle", "on": ["handoff_table"], "held_by": None,
                                  "aabb_center_m": [.05, 0, .595], "orientation_xyzw": [0, 0, 0, 1],
                                  "linear_velocity_m_s": [0, 0, 0], "angular_velocity_rad_s": [0, 0, 0]}]}
            snapshot = AsyncMock(side_effect=[dict(state, tick=1), dict(state, tick=2)])
            return await check.verify(report, snapshot, stop, lambda event: None)

        rows = await execute(self.plan, dispatch, lambda *args: None, asyncio.Event())
        self.assertEqual(rows["prepare"]["status"], "failed")
        self.assertIn("0.045", rows["prepare"]["failure_reason"])
        self.assertEqual(rows["deliver"]["status"], "skipped")
        self.assertIsNone(rows["deliver"]["started_at"])
