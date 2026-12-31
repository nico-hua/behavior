"""Check the hotel room layout and the two prerequisites for delivering water."""
import asyncio
import unittest

from behavior_runtime import ROOT
from behavior_runtime.config import load_scene
from central_planner.models import Plan
from central_planner.scheduler import execute


class HotelTurnoverTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = load_scene(ROOT / "configs/scenes/hotel_turnover.yaml")

    def test_scene_supports_both_transfers(self):
        objects = self.scene.objects
        self.assertEqual({key: objects[key]["initial_relations"]["on"] for key in self.scene.by_role("graspable")},
                         {"water_bottle": "high_shelf", "can": "destination_table"})
        self.assertEqual(objects["water_bottle"]["max_tilt_deg"], 12)
        for key in ("handoff_table", "destination_table"):
            self.assertEqual(objects[key]["placement_radius_m"], .045)
            self.assertIn("single_slot", objects[key]["roles"])
        self.assertEqual(set(self.scene.by_role("navigation_station")),
                         {"handoff_table", "destination_table", "return_table"})

    async def test_delivery_waits_for_either_slower_branch(self):
        plan = Plan.model_validate({"tasks": [
            {"id": "prepare", "robot_id": "franka_1", "description": "取瓶交接"},
            {"id": "clear", "robot_id": "stretch_1", "description": "清理绿色桌"},
            {"id": "deliver", "robot_id": "stretch_1", "description": "送达绿色桌",
             "depends_on": ["prepare", "clear"]},
        ]})
        plan.validate_for(set(self.scene.robots))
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

                rows = await execute(plan, dispatch, changed, asyncio.Event())
                self.assertEqual(rows["deliver"]["status"], "succeeded")
                self.assertLess(changes.index((slow, "running")), changes.index((fast, "succeeded")))
                self.assertLess(changes.index((slow, "succeeded")), changes.index(("deliver", "running")))
