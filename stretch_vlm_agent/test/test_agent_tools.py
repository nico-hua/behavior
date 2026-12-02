import json
import math
import unittest

from agent.tools import SCHEMAS, parse_tool_call


def parse(name, **arguments):
    return parse_tool_call({"function": {"name": name, "arguments": json.dumps(arguments)}})[1]


class AgentToolTests(unittest.TestCase):
    def test_named_targets_match_advertised_roles(self):
        nav = SCHEMAS["navigate"]["properties"]["target"]["anyOf"][0]
        graspable = {"can", "red_cube", "water_bottle"}
        self.assertEqual(set(nav["enum"]), graspable | {"blue_table", "brown_table", "trash_bin"})
        for target in nav["enum"]:
            self.assertEqual(parse("navigate", target=target), {"target": target})
        for tool, parameter, choices in [
            ("pick", "target", graspable),
            ("place_on", "object", graspable),
            ("place_in", "object", graspable),
            ("place_on", "target", {"blue_table", "brown_table"}),
            ("place_in", "target", {"trash_bin"}),
        ]:
            self.assertEqual(set(SCHEMAS[tool]["properties"][parameter]["enum"]), choices)
        for obj in graspable:
            with self.subTest(obj=obj):
                self.assertEqual(parse("pick", target=obj), {"target": obj})
                for tool, target in [("place_on", "blue_table"), ("place_in", "trash_bin")]:
                    self.assertEqual(parse(tool, object=obj, target=target), {"object": obj, "target": target})
        for tool, arguments in [
            ("navigate", {"target": "door_12"}),
            ("pick", {"target": "blue_table"}),
            ("pick", {"target": "source_table"}),
            ("pick", {"target": ["can"]}),
            ("place_on", {"object": "can", "target": "trash_bin"}),
            ("place_in", {"object": "can", "target": "brown_table"}),
            ("place_in", {"object": "blue_table", "target": "trash_bin"}),
            ("place_in", {"object": "red_cube", "target": "water_bottle"}),
            ("place_on", {"object": "water_bottle", "target": "red_cube"}),
        ]:
            with self.subTest(tool=tool, arguments=arguments), self.assertRaises(ValueError):
                parse(tool, **arguments)

    def test_table_aliases_normalize_in_valid_roles(self):
        for alias, name in [("source_table", "blue_table"), ("target_table", "brown_table")]:
            self.assertEqual(parse("navigate", target=alias)["target"], name)
            self.assertEqual(parse("place_on", object="can", target=alias)["target"], name)

    def test_navigation_points_accept_only_finite_world_coordinates(self):
        for point in ([0, 1.5], [-.5, .2, math.pi]):
            self.assertEqual(parse("navigate", target=point)["target"], point)
        for point in ([1], [1, 2, 3, 4], [False, 0], [1, float("inf")],
                      [1, float("nan")], [1, "2"], [10**400, 0]):
            with self.subTest(point=point), self.assertRaises(ValueError):
                parse("navigate", target=point)

    def test_look_requires_an_axis_and_accepts_joint_limits(self):
        schema = SCHEMAS["look"]
        self.assertEqual(schema.get("minProperties"), 1)
        with self.assertRaises(ValueError):
            parse("look")
        for axis, endpoints in [("pan_deg", (-3.9, 1.5)), ("tilt_deg", (-1.53, .79))]:
            lo, hi = map(math.degrees, endpoints)
            for angle in (lo, hi):
                self.assertEqual(parse("look", **{axis: angle})[axis], angle)
            for angle in (lo - .01, hi + .01, "1", True):
                with self.assertRaises(ValueError):
                    parse("look", **{axis: angle})

    def test_no_argument_tools_reject_extra_fields(self):
        for name in ("observe", "get_robot_pose", "release"):
            self.assertEqual(parse(name), {})
            with self.assertRaises(ValueError):
                parse(name, target="can")

