"""CPU unit tests of reset orchestration with an in-memory scene."""
import json
import math
import sys
import unittest
from enum import IntEnum
from types import SimpleNamespace
from unittest.mock import patch

from robot.reset_scene import SceneReset


class OnTop:
    pass


class Inside:
    pass


class Touching:
    pass


class CachedRelation:
    """Like OG's kinematic cache when a settled object is asleep at the next read."""
    def __init__(self, evaluate):
        self.evaluate = evaluate
        self.cache = {}

    def get_value(self, other):
        if other not in self.cache:
            self.cache[other] = self.evaluate(other)
        return self.cache[other]

    def clear_cache(self):
        self.cache.clear()



class Grasp(IntEnum):
    FALSE, UNKNOWN, TRUE = -1, 0, 1


class Body:
    def __init__(self, xyz):
        self.xyz, self.quat = list(xyz), [0., 0., 0., 1.]
        self.linear, self.angular = [0.] * 3, [0.] * 3

    def get_position_orientation(self):
        return self.xyz, self.quat

    def get_linear_velocity(self):
        return self.linear

    def get_angular_velocity(self):
        return self.angular


class Robot(Body):
    def __init__(self):
        super().__init__((-.85, 0., 0.))
        self.position, self.velocity = [.5, .6], [0., 0.]
        self.joints = {"lift": SimpleNamespace(joint_type="PrismaticJoint"),
                       "finger": SimpleNamespace(joint_type="RevoluteJoint")}
        self.arm_names = ["0"]
        self._ag_obj_constraints = {"0": None}
        self._ag_obj_constraint_params = {"0": None}
        self._ag_obj_in_hand = {"0": None}
        self._ag_release_counter = {"0": None}

    def is_grasping(self, arm="default", candidate_obj=None):
        return Grasp.TRUE if self._ag_obj_in_hand["0"] is not None and self._ag_release_counter["0"] is None else Grasp.FALSE

    def release_grasp_immediately(self, arm):
        if self._ag_obj_constraints[arm] is not None:
            for mapping in (self._ag_obj_in_hand, self._ag_obj_constraint_params, self._ag_obj_constraints, self._ag_release_counter):
                mapping[arm] = None

    def get_joint_positions(self):
        return self.position

    def get_joint_velocities(self):
        return self.velocity


class Fixture:
    def __init__(self):
        self.robot, self.can = Robot(), Body((-.09, -.62, .571))
        self.source = Body((-.09, -.62, .25))
        self.trash = Body((.92, -.62, .20))
        self.target = Body((.42, -.62, .255))
        self.support, self.in_bin = self.source, False
        can_contact = CachedRelation(lambda table: table is self.support)
        self.can.states = {Touching: can_contact, OnTop: CachedRelation(can_contact.get_value),
                           Inside: CachedRelation(lambda target: self.in_bin)}
        self.objects = dict(can=self.can, blue_table=self.source, trash_bin=self.trash, brown_table=self.target)
        self.water_bottle = Body((.52, -.62, .61))
        bottle = self.water_bottle
        bottle.support = self.target
        bottle.in_bin = False
        contact = CachedRelation(lambda target: target is bottle.support)
        bottle.states = {Touching: contact, OnTop: CachedRelation(contact.get_value),
                         Inside: CachedRelation(lambda target: bottle.in_bin)}
        self.objects["water_bottle"] = bottle
        self.head_target = [0., 0.]
        self.q, self.grip, self.base_cmd = [.5], 1., (0., 0.)
        self.arm, self.phase, self.nav_goal = "0", None, None
        self.current_skill, self.current_skill_id = None, None
        self.step_count, self.control_steps, self.bad_settle = 71, 0, False
        self.scene = self

    def resolve(self, name):
        return self.objects[name]

    def command(self):
        self.base_cmd = (0., 0.)
        return (tuple(self.q), self.grip)

    def dump_state(self, serialized=False):
        # OG can hand out live tensor views, including root velocities.
        fields = ("xyz", "quat", "linear", "angular")
        return {"robot": {k: getattr(self.robot, k) for k in (*fields, "position", "velocity")},
                **{name: {k: getattr(self.objects[name], k) for k in fields}
                   for name in ("can", "water_bottle")}}

    def load_state(self, state, serialized=False):
        if self.robot._ag_obj_constraints["0"] is not None:
            raise RuntimeError("Must release the live sticky joint before restoring body transforms")
        for name, data in state.items():
            obj = getattr(self, name)
            for key, value in data.items():
                setattr(obj, key, value)
        self.support, self.in_bin = self.source, False

    def step(self, action):
        self.control_steps += 1
        if self.robot._ag_release_counter["0"] is not None:
            self.robot._ag_release_counter["0"] = None
            self.robot._ag_obj_in_hand["0"] = None
        if self.bad_settle:
            self.support = self.target
            self.robot.quat[:] = [0., math.sqrt(.5), 0., math.sqrt(.5)]

    def disturb(self, pending=False):
        self.robot.xyz[0] += .9
        self.robot.quat[:] = [0., 0., 1., 0.]
        self.robot.linear[0], self.can.angular[2] = 1., 5.
        self.robot.position[:], self.robot.velocity[:] = [.1, .14], [.4, 2.]
        self.can.xyz[:] = [.8, -.6, .3]
        self.robot._ag_obj_in_hand["0"] = self.can
        self.robot._ag_obj_constraints["0"] = None if pending else "joint"
        self.robot._ag_obj_constraint_params["0"] = None if pending else {"target_obj": self.can}
        self.robot._ag_release_counter["0"] = 0 if pending else None
        self.support, self.in_bin = self.target, True
        self.q[0], self.grip, self.base_cmd = .12, -1., (.3, .4)
        self.current_skill, self.current_skill_id, self.phase, self.nav_goal = "navigate", "old", "drive", [1., 0.]


class SceneResetTests(unittest.TestCase):
    def setUp(self):
        shim = SimpleNamespace(OnTop=OnTop, Inside=Inside, Touching=Touching)
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, {"omnigibson.object_states": shim}).start()
        self.fixture = Fixture()

    def test_fleet_reset_restores_all_robots_and_custom_relations_once(self):
        from robot.reset_scene import FleetReset
        left, right = self.fixture, Fixture()
        adapters = {"left": left, "right": right}
        calls = []
        class World:
            def dump_state(self, serialized=False):
                return {k: f.dump_state() for k, f in adapters.items()}

            def load_state(self, state, serialized=False):
                calls.append("load")
                for k, f in adapters.items():
                    f.load_state(state[k])

        def idle():
            for f in adapters.values():
                f.step(f.command())

        def measure():
            return [{"id": "prop", "on": ["desk"] if left.support == left.source else [],
                     "position_m": left.can.xyz.copy()}]
        scene = SimpleNamespace(objects={"prop": {"initial_relations": {"on": "desk"}}})
        runtime = SimpleNamespace(adapters=adapters, env=SimpleNamespace(scene=World()), idle=idle, measure=measure)
        reset = FleetReset(runtime, scene)
        for f in adapters.values():
            f.disturb()
        self.assertTrue(reset.restore()["success"])
        self.assertEqual(calls, ["load"])
        self.assertEqual(right.grip, 1.)
        self.assertEqual(right.control_steps, 12)
        left.bad_settle = True
        self.assertFalse(reset.restore()["success"])

    def test_fleet_reset_accepts_fixed_arm_without_head_or_base_controls(self):
        from robot.reset_scene import FleetReset

        arm = self.fixture
        del arm.head_target, arm.base_cmd, arm.nav_goal
        world = SimpleNamespace(adapters={"arm": arm}, env=arm, measure=lambda: [],
                                idle=lambda: arm.step((tuple(arm.q), arm.grip)))
        scene = SimpleNamespace(objects={})
        reset = FleetReset(world, scene)
        arm.q[0], arm.grip = .11, -1.
        self.assertTrue(reset.restore()["success"])
        self.assertEqual((arm.q, arm.grip), ([.5], 1.))
        self.assertFalse(hasattr(arm, "head_target") or hasattr(arm, "base_cmd"))

        arm.extra = {"target": [1., 2.]}
        arm.capture_controls = lambda: {"extra": arm.extra}
        arm.restore_controls = lambda state: setattr(arm, "extra", state["extra"])
        reset = FleetReset(world, scene)
        for _ in range(2):
            arm.extra["target"][0] = 100.
            self.assertTrue(reset.restore()["success"])
            self.assertEqual(arm.extra["target"], [1., 2.])

    def test_repeatable_reset_releases_before_restoring_and_reapplies_startup_targets(self):
        f = self.fixture
        resetter = SceneReset.capture(f, f)
        for pending in (False, True, False):
            with self.subTest(pending=pending):
                f.disturb(pending)
                f.head_target[:] = [1.2, -.6]
                result = resetter.restore()
                self.assertTrue(result["success"], result)
                json.dumps(result, allow_nan=False)
                self.assertEqual(f.robot.xyz, [-.85, 0., 0.])
                self.assertEqual(f.robot.quat, [0., 0., 0., 1.])
                self.assertEqual(f.robot.velocity, [0., 0.])
                self.assertEqual(f.can.angular, [0., 0., 0.])
                self.assertEqual(f.can.xyz, [-.09, -.62, .571])
                self.assertEqual(f.q, [.5])
                self.assertEqual(f.head_target, [0., 0.])
                self.assertTrue(result["checks"]["head_target_restored"])
                self.assertEqual(f.grip, 1.)
                self.assertEqual(f.base_cmd, (0., 0.))
                self.assertEqual(f.step_count, 71)
                self.assertEqual((f.current_skill, f.current_skill_id, f.phase, f.nav_goal), (None,)*4)
                self.assertIsNone(f.robot._ag_obj_in_hand["0"])
                self.assertIs(f.support, f.source)

    def test_checks_physical_postsettle_state_and_preserves_a_retryable_baseline(self):
        f = self.fixture
        resetter = SceneReset.capture(f, f)
        f.bad_settle = True
        result = resetter.restore()
        self.assertFalse(result["success"])
        self.assertFalse(result["checks"]["robot_upright"])
        self.assertFalse(result["checks"]["can_on_source_table"])
        self.assertGreater(f.control_steps, 0)
        f.bad_settle = False
        self.assertTrue(resetter.restore()["success"])

    def test_physical_relations_follow_a_bottle_that_settled_before_the_next_sample(self):
        from robot.props import read_prop_relations
        f = self.fixture
        tables = {"blue_table": f.source, "brown_table": f.target}
        bottle = f.water_bottle
        before = read_prop_relations(bottle, tables, f.trash)
        self.assertEqual(before, {"on_tables": ["brown_table"], "inside_trash_bin": False})
        bottle.support = f.source
        # Both the OnTop result and its Touching dependency hold the previous value.
        self.assertFalse(bottle.states[OnTop].get_value(f.source))
        self.assertFalse(bottle.states[Touching].get_value(f.source))
        after = read_prop_relations(bottle, tables, f.trash)
        self.assertEqual(after, {"on_tables": ["blue_table"], "inside_trash_bin": False})
        bottle.in_bin = True
        bottle.support = None
        self.assertEqual(read_prop_relations(bottle, tables, f.trash),
                         {"on_tables": [], "inside_trash_bin": True})

    def test_reset_restores_bottle_and_detects_missing_table_contact(self):
        f = self.fixture
        bottle = f.water_bottle
        original = bottle.xyz.copy()
        resetter = SceneReset.capture(f, f)
        bottle.xyz[0] += 1.
        bottle.angular[2] = 3.
        result = resetter.restore()
        self.assertTrue(result["success"], result)
        self.assertEqual(bottle.xyz, original)
        self.assertEqual(bottle.angular, [0., 0., 0.])
        self.assertTrue(result["checks"]["water_bottle_on_brown_table"])
        bottle.support = f.trash
        self.assertIn("water_bottle_on_brown_table", resetter.restore()["failed_checks"])

    def test_detects_unrestored_fixed_fixture_transforms(self):
        for name in ("blue_table", "trash_bin", "brown_table"):
            with self.subTest(fixture=name):
                f = Fixture()
                resetter = SceneReset.capture(f, f)
                # Simulate a registry load silently omitting this fixture.
                fixture = f.resolve(name)
                fixture.xyz[1] += .05
                fixture.quat[:] = [0., 0., math.sin(.1), math.cos(.1)]
                result = resetter.restore()
                self.assertFalse(result["success"])
                self.assertCountEqual(result["failed_checks"],
                                      [f"{name}_position_error_m", f"{name}_rotation_error_rad"])
                for checkpoint in result["checkpoints"]:
                    self.assertAlmostEqual(checkpoint["metrics"][f"{name}_position_error_m"], .05)
                    self.assertAlmostEqual(checkpoint["metrics"][f"{name}_rotation_error_rad"], .2)

    def test_rejects_an_initial_baseline_which_already_holds_the_can_or_lacks_support(self):
        f = self.fixture
        f.robot._ag_obj_in_hand["0"] = f.can
        with self.assertRaises(ValueError):
            SceneReset.capture(f, f)
        f.robot._ag_obj_in_hand["0"] = None
        f.support = f.target
        with self.assertRaises(ValueError):
            SceneReset.capture(f, f)


if __name__ == "__main__":
    unittest.main()
