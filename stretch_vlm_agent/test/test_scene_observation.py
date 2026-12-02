"""CPU regressions for world-frame VLM observations."""
import math
import unittest
from types import SimpleNamespace

from robot.scene_observation import read_geometry


class Body:
    def __init__(self, name, category, position, orientation=(0, 0, 0, 1), visual_only=False):
        self.name = name
        self.category = category
        self.position = list(position)
        self.orientation = list(orientation)
        self.visual_only = visual_only

    def get_position_orientation(self, frame):
        if frame != "world":
            raise AssertionError("world pose required")
        return self.position, self.orientation

    @property
    def aabb(self):
        if self.visual_only:
            raise AssertionError("visual-only object has no collision extent")
        return [x - 0.1 for x in self.position], [x + 0.1 for x in self.position]


class GeometryTests(unittest.TestCase):
    def test_new_skill_targets_expose_their_scene_categories_and_known_color(self):
        robot = Body("robot_1", "agent", (0, 0, 0))
        cube = Body("red_cube", "cube", (0, 0, .54))
        bottle = Body("water_bottle", "bottle_of_water", (1, 0, .62))
        env = SimpleNamespace(scene=SimpleNamespace(objects=[robot, cube, bottle]), robots=[robot])
        adapter = SimpleNamespace(robot=robot, objects={obj.name: obj for obj in (cube, bottle)})
        rows, _ = read_geometry(env, adapter)
        self.assertEqual([(row["id"], row["category"], row["color"], row["skill_target"]) for row in rows],
                         [("red_cube", "cube", "red", True), ("water_bottle", "bottle_of_water", None, True)])

    def test_registry_pose_and_collision_bounds_are_live_and_world_framed(self):
        robot = Body("robot_1", "agent", (1, 2, 0), (0, 0, math.sqrt(.5), math.sqrt(.5)))
        other_robot = Body("robot_2", "agent", (2, 0, 0))
        table = Body("blue_table", "object", (3, 4, .25))
        floor = Body("floors_0", "floors", (0, 0, 0))
        light = Body("light_0", "light", (1, 0, 2), visual_only=True)
        env = SimpleNamespace(scene=SimpleNamespace(objects=[table, robot, floor, light, other_robot]),
                              robots=[robot, other_robot])
        adapter = SimpleNamespace(robot=robot, objects={"blue_table": table})
        rows, pose = read_geometry(env, adapter)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(set(by_id), {"blue_table", "floors_0", "light_0"})
        self.assertTrue(by_id["blue_table"]["skill_target"])
        self.assertFalse(by_id["floors_0"]["skill_target"])
        self.assertEqual(by_id["blue_table"]["color"], "blue")
        self.assertEqual(by_id["floors_0"]["category"], "floors")
        self.assertIsNone(by_id["light_0"]["aabb_m"])
        self.assertEqual(by_id["blue_table"]["aabb_m"]["min"], [2.9, 3.9, .15])
        self.assertEqual(pose["position_m"], [1, 2, 0])
        self.assertEqual(pose["orientation_xyzw"], robot.orientation)
        self.assertAlmostEqual(pose["yaw_rad"], math.pi / 2)
        robot.position[0] = 9
        table.position[2] = 3
        new_rows, new_pose = read_geometry(env, adapter)
        self.assertEqual(pose["position_m"][0], 1)
        self.assertEqual(new_pose["position_m"][0], 9)
        self.assertEqual(next(r for r in new_rows if r["id"] == "blue_table")["position_m"][2], 3)
