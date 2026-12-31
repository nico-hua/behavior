"""Exercise the fleet reset protocol with in-memory robot and scene states."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from behavior_runtime.sim.reset_scene import FleetReset


class Body:
    def __init__(self):
        self.state = {"xyz": [0., 0., 0.], "joint": [.5]}
        self.joints = {"lift": SimpleNamespace(joint_type="PrismaticJoint")}

    def get_position_orientation(self):
        return self.state["xyz"], [0., 0., 0., 1.]

    def get_linear_velocity(self):
        return [0., 0., 0.]

    def get_angular_velocity(self):
        return [0., 0., 0.]

    def get_joint_positions(self):
        return self.state["joint"]

    def get_joint_velocities(self):
        return [0.]


class Arm(Body):
    arm_names = ("0",)

    def __init__(self):
        super().__init__()
        self._ag_obj_in_hand = {"0": None}
        self._ag_release_counter = {"0": None}
        self._ag_obj_constraints = {"0": None}
        self._ag_obj_constraint_params = {"0": None}

    def is_grasping(self, arm):
        return SimpleNamespace(name="TRUE" if self._ag_obj_in_hand[arm] else "FALSE")

    def release_grasp_immediately(self, arm):
        self._ag_obj_in_hand[arm] = self._ag_release_counter[arm] = None
        self._ag_obj_constraints[arm] = self._ag_obj_constraint_params[arm] = None


class Adapter:
    def __init__(self, robot):
        self.robot = robot
        self.targets = {"joints": [.5]}

    def capture_controls(self):
        return self.targets

    def restore_controls(self, state):
        self.targets = state

    def controls_idle(self):
        return self.targets["joints"] == [.5]


class FleetResetTests(unittest.TestCase):
    def setUp(self):
        self.arm = Arm()
        self.adapters = {"fixed": Adapter(self.arm), "mobile": Adapter(Body())}
        self.objects = [{"id": "item", "on": ["desk"], "position_m": [0., 0., .6]},
                        {"id": "desk", "position_m": [0., 0., .3], "orientation_xyzw": [0., 0., 0., 1.]}]
        self.scene = SimpleNamespace(objects={
            "item": {"initial_relations": {"on": "desk"}},
            "desk": {"simulation": {"fixed_base": True}, "initial_relations": {}},
        })

        # Return live nested views to check the baseline survives subsequent mutations.
        def dump_state(serialized):
            return {rid: a.robot.state for rid, a in self.adapters.items()}

        def load_state(state, serialized):
            self.assertIsNone(self.arm._ag_obj_constraints["0"])
            for rid, a in self.adapters.items():
                a.robot.state = state[rid]

        physics = SimpleNamespace(dump_state=dump_state, load_state=Mock(side_effect=load_state))
        self.world = SimpleNamespace(adapters=self.adapters, env=SimpleNamespace(scene=physics),
                                     idle=Mock(), measure=lambda: deepcopy(self.objects))

    def test_one_scene_load_releases_grasps_and_restores_each_adapter_repeatedly(self):
        reset = FleetReset(self.world, self.scene)
        for attempt in (1, 2):
            for a in self.adapters.values():
                a.robot.state["xyz"][0] = 1.
                a.robot.state["joint"][0] = .1
                a.targets["joints"][0] = .1
                a.phase, a.current_skill, a.current_skill_id = "closing", "pick", "old"
                a.step_count = 1234
            self.arm._ag_obj_constraints["0"] = "sticky"
            self.arm._ag_obj_in_hand["0"] = "item"
            result = reset.restore()
            self.assertTrue(result["success"], result)
            self.assertEqual(self.world.env.scene.load_state.call_count, attempt)
            self.assertEqual(self.world.idle.call_count, attempt * 12)
            self.assertEqual([c["step"] for c in result["checkpoints"]], [8, 12])
            for a in self.adapters.values():
                self.assertEqual(a.robot.state, {"xyz": [0., 0., 0.], "joint": [.5]})
                self.assertEqual(a.targets, {"joints": [.5]})
                self.assertEqual(a.step_count, 0)
                self.assertEqual((a.phase, a.current_skill, a.current_skill_id), (None, None, None))

    def test_settled_pose_and_relation_are_verified_before_allowing_reuse(self):
        reset = FleetReset(self.world, self.scene)

        def disturb():
            self.arm.state["joint"][0] = .9
            self.objects[0]["on"] = []
            self.objects[1]["position_m"][1] = .02
            self.objects[1]["orientation_xyzw"] = [0., 0., 1., 0.]

        self.world.idle.side_effect = disturb
        result = reset.restore()
        self.assertFalse(result["success"])
        for check in result["checkpoints"]:
            self.assertCountEqual(check["failed_checks"], [
                "fixed.lift", "item.on.desk", "desk.position", "desk.orientation"])
        self.world.idle.side_effect = None
        self.objects[0]["on"] = ["desk"]
        self.objects[1].update(position_m=[0., 0., .3], orientation_xyzw=[0., 0., 0., 1.])
        self.assertTrue(reset.restore()["success"])

    def test_initial_pending_release_or_missing_support_prevents_snapshot(self):
        self.arm._ag_release_counter["0"] = 0
        with self.assertRaisesRegex(ValueError, "fixed.idle"):
            FleetReset(self.world, self.scene)
        self.arm.release_grasp_immediately("0")
        self.objects[0]["on"].clear()
        with self.assertRaisesRegex(ValueError, "item.on.desk"):
            FleetReset(self.world, self.scene)

    def test_reset_verifies_unexpected_contact_and_restores_variant_before_settling(self):
        self.objects[0].update(inside=[], held_by=None)
        reset = FleetReset(self.world, self.scene)
        self.objects[0]["inside"] = ["another_container"]
        self.objects[0]["held_by"] = "fixed"
        applied = Mock()
        self.world.idle.side_effect = lambda: applied.assert_called_once_with()
        result = reset.restore(after_load=applied)
        self.assertFalse(result["success"])
        self.assertCountEqual(result["checkpoints"][0]["failed_checks"], ["item.inside", "item.held_by"])

    def test_variant_is_explicit_and_repeatable(self):
        from behavior_runtime.simulation import apply_variant
        apply_variant(self.adapters, "default")
        with self.assertRaises(ValueError):
            apply_variant(self.adapters, "red")
        self.adapters["fixed"].set_variant = Mock()
        for _ in range(3):
            apply_variant(self.adapters, "gray")
        self.assertEqual([c.args for c in self.adapters["fixed"].set_variant.call_args_list],
                         [("gray",)] * 3)
