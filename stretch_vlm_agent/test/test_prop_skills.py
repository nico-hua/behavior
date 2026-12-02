"""Placement geometry for the two tabletop stations."""
import json
import unittest
from pathlib import Path

from robot.props import INITIAL_TABLES, table_drop_point


class SceneLayoutTests(unittest.TestCase):
    def test_each_table_starts_with_one_graspable_object(self):
        path = Path(__file__).resolve().parents[1] / "robot" / "scene.json"
        objects = {obj["name"]: obj for obj in json.loads(path.read_text())["objects"]}
        self.assertNotIn("red_cube", objects)
        self.assertEqual(INITIAL_TABLES, {"can": "blue_table", "water_bottle": "brown_table"})
        for name, table_name in INITIAL_TABLES.items():
            prop, table = objects[name], objects[table_name]
            for axis in (0, 1):
                offset = abs(prop["position"][axis] - table["position"][axis])
                self.assertLess(offset, table["scale"][axis] / 2)


class TableDropTests(unittest.TestCase):
    bounds = ((-.20, -.21, 0.), (.20, .21, .5))
    extent = (.06, .06, .08)
    held_xy = (.01, .4)
    arm_xy = (0., -1.)

    def point(self, obstacles):
        return table_drop_point(self.bounds, self.extent, self.held_xy, self.arm_xy, obstacles)

    def test_preserves_center_when_clear_and_stays_on_the_arm_axis(self):
        self.assertEqual(self.point([]), (.01, 0.))
        on_floor = ((-.04, -.04, .0), (.04, .04, .10))
        self.assertEqual(self.point([on_floor]), (.01, 0.))

    def test_moves_toward_near_edge_to_avoid_can_at_center(self):
        can = ((-.03, -.03, .5), (.03, .03, .64))
        x, y = self.point([can])
        self.assertAlmostEqual(x, self.held_xy[0])
        self.assertGreater(y, .06)
        self.assertLess(y + self.extent[1]/2, self.bounds[1][1])

    def test_occupied_table_or_misaligned_base_cannot_release(self):
        with self.assertRaisesRegex(ValueError, "clear"):
            self.point([((-.20, -.21, .5), (.20, .21, .6))])
        with self.assertRaisesRegex(ValueError, "clear"):
            table_drop_point(self.bounds, self.extent, (.5, .4), self.arm_xy, [])


class GraspHeightTests(unittest.TestCase):
    def test_short_block_clears_table_and_stays_below_its_top(self):
        from robot.props import grasp_height
        self.assertGreaterEqual(grasp_height(.50, .57), .56)
        self.assertLess(grasp_height(.50, .57), .566)

    def test_taller_props_keep_the_center_grasp(self):
        from robot.props import grasp_height
        self.assertAlmostEqual(grasp_height(.50, .634), .567)
        self.assertAlmostEqual(grasp_height(.51, .705), .6075)
