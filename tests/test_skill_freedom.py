"""Counterexamples for task-specific restrictions. No Kit or model calls."""
from importlib import import_module
from importlib.util import find_spec, module_from_spec
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

try:
    import numpy as np
    import torch
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "torch"}:
        raise
    raise unittest.SkipTest("Control tests require NumPy and PyTorch") from exc

from robot_agents.freight_vlm_agent.robot.adapter import FreightAdapter
from robot_agents.turtlebot_vlm_agent.adapter import TurtleBotAdapter


def adapter_module(model):
    import_module(f"robot_agents.{model}_vlm_agent.robot.motion")
    spec = find_spec(f"robot_agents.{model}_vlm_agent.robot.adapter")
    module = module_from_spec(spec)
    controller = SimpleNamespace(IsGraspingState=SimpleNamespace(TRUE=True, FALSE=False))
    states = SimpleNamespace(OnTop="on", Touching="touch")
    with patch.dict(sys.modules, {"omnigibson.controllers.controller_base": controller,
                                  "omnigibson.object_states": states}):
        spec.loader.exec_module(module)
    return module


def run(motion):
    while True:
        try:
            next(motion)
        except StopIteration as done:
            return done.value


def body(name, xyz, size):
    center, extent = torch.tensor(xyz), torch.tensor(size)
    return SimpleNamespace(name=name, aabb_center=center, aabb_extent=extent,
                           aabb=(center-extent/2, center+extent/2),
                           states={"on": MagicMock(), "touch": MagicMock()},
                           get_position_orientation=lambda: (center, torch.tensor([0., 0., 0., 1.])))


class Skills(unittest.TestCase):
    def test_model_profiles_and_prompts_have_no_scene_recipe(self):
        root = Path(__file__).resolve().parents[1]
        files = [*root.glob("configs/robot_types/*/skills.yaml"), *root.glob("robot_agents/**/assigned.md")]
        self.assertGreaterEqual(len(files), 12)
        for path in files:
            with self.subTest(file=path):
                self.assertNotRegex(path.read_text(encoding="utf-8"),
                                    r"water_bottle|cookie_box|blue_tote|shipping_table|milk_carton|"
                                    r"breakfast_|dock_[ab]|sign_station|access_sign|finish_at|"
                                    r"牛奶|饼干|易拉罐|三件|绿牌|红牌|交接桌|先调用|依次调用")

    def test_tote_lifts_with_empty_or_custom_load_and_detects_loss(self):
        module = adapter_module("r1")
        r = module.R1Adapter.__new__(module.R1Adapter)
        r.tote = "crate"
        r.box = body("crate", [.0, -.62, .596], [.58, .28, .16])
        r.objects = {"crate": r.box, "bench": body("bench", [.0, -.62, .255], [.62, .36, .51]),
                     "jar": body("jar", [.0, -.62, .62], [.05, .05, .18])}
        r.surfaces = ["bench"]
        r.items = ["jar"]
        r.holding = lambda: False
        r.hand_holds = lambda *args: True
        r.drive = r.move = r.clamp = lambda *args: iter(())
        r.tip = lambda arm: np.array([.274 if arm == "left" else -.274, 0., 0.])
        for x in (.6, 0.):
            r.stage = "empty_hands"
            r.objects["jar"].aabb_center[0] = x
            self.assertEqual(r.packed(), [] if x else ["jar"])
            run(r.grasp_tote("crate"))
            r.guard("crate")
        r.objects["jar"].aabb_center[0] = .6
        with self.assertRaisesRegex(RuntimeError, "cargo"):
            r.guard("crate")

    def test_pick_uses_current_support_and_grasp_not_item_name(self):
        module = adapter_module("r1")
        r = module.R1Adapter.__new__(module.R1Adapter)
        r.stage, r.items, r.surfaces = "empty_hands", ["jar"], ["table_1", "table_2"]
        jar = body("jar", [.2, -.62, .6], [.06, .06, .17])
        r.objects = {"jar": jar, "table_1": object(), "table_2": object()}
        r.scene = SimpleNamespace(objects={"jar": {"simulation": {}}})
        r.base_pose = lambda: (np.zeros(3), 0.)
        r.holding = lambda: False
        r.drive = r.move = lambda *args, **kwargs: iter(())
        r.clamp = MagicMock(return_value=iter(()))
        jar.states["on"].get_value.side_effect = lambda surface: surface is r.objects["table_2"]
        run(r.pick("jar"))
        r.clamp.assert_called_once_with(["left"], "jar")
        r.surfaces = ["table_1"]
        with self.assertRaisesRegex(ValueError, "reachable"):
            run(r.pick("jar"))

    def test_tote_free_space_follows_measured_occupancy(self):
        from robot_agents.r1_vlm_agent.robot.motion import free_slot
        half = [.04, .05, .09]
        positions = []
        for _ in range(3):
            x = free_slot(half, positions)
            self.assertTrue(all(abs(x - other) > .10 for other, _ in positions))
            positions.append((x, half[0]))
        with self.assertRaises(ValueError):
            free_slot(half, positions)
        with self.assertRaises(ValueError):
            free_slot([.04, .15, .09], [])

    def test_fetch_closes_empty_cabinet_and_uses_unrelated_reachable_surface(self):
        module = adapter_module("fetch")
        f = module.FetchAdapter.__new__(module.FetchAdapter)
        f.cabinet_surface = "inner"
        f.surfaces = ["inner", "side", "desk"]
        f.holding = lambda obj=None: False
        f.dock = lambda *args: iter(())
        f.public_state = f.status = lambda: {"door_open": False, "door_closed": True}
        self.assertTrue(run(f.slide(False))["door_closed"])
        f.bodies = {"pear": body("pear", [.1, -.80, .66], [.05, .05, .1]),
                    "desk": body("desk", [.2, -.80, .29], [.3, .3, .58])}
        f.scene = SimpleNamespace(by_role=lambda role: ["pear"])
        f.supported = lambda name, surface: surface == "side"
        with self.assertRaises(RuntimeError):
            run(f.pick("pear", True))
        f.supported = MagicMock(side_effect=[True, False])
        f.grasp = f.move = f.release = lambda *args, **kwargs: iter(())
        run(f.pick("pear", False))
        f.holding = lambda obj=None: True
        f.supported = lambda *args: True
        f.tip = lambda: np.array([.1, -.56, .71])
        self.assertEqual(run(f.place("pear", "desk"))["placed_on"], "desk")

    def test_freight_can_deliver_in_either_direction(self):
        f = FreightAdapter.__new__(FreightAdapter)
        f.stations = {"west": (-.42, -.7), "east": (.68, -.7)}
        f.tilts, f.radius, f.others = {"parcel": 12.}, .045, []
        f.command = lambda: None
        def drive(goal, cargo):
            yield None
            return {"dock": next(k for k, point in f.stations.items() if point == goal), "cargo": cargo}
        f._drive = drive
        for start, end in [("east", "west"), ("west", "east")]:
            f.last_state = {"dock": start, "cargo": ["parcel"], "offset_m": .01, "tilt_deg": 1.,
                            "mount_error_m": .001, "braked": True}
            result = run(f.execute_skill("transport", {"target": end}))
            self.assertEqual(result, {"dock": end, "cargo": ["parcel"]})
            f.last_state["cargo"] = []
            with self.assertRaises(RuntimeError):
                run(f.execute_skill("transport", {"target": end}))

    def test_freight_departure_checks_physical_clearance_at_any_station(self):
        f = FreightAdapter.__new__(FreightAdapter)
        state = {"tray_position_m": [-.58, -.62, .51]}
        f.base_pose = lambda: ([-.42, -.7, .02], 0.)
        other = body("mobile", [-.42, 0., 0.], [.3, .3, .3])
        other.controller_action_idx = {"base": [0, 1]}
        f.others = [other]
        with self.assertRaisesRegex(RuntimeError, "clearance"):
            f.check_departure(state)
        other.controller_action_idx = {"arm": []}
        other.eef_links = {"arm": body("tip", [-.6, -.6, .7], [.1, .1, .1])}
        with self.assertRaisesRegex(RuntimeError, "arm"):
            f.check_departure(state)
        other.eef_links["arm"].aabb_center[2] = 1.25
        f.check_departure(state)

    def test_turtlebot_variant_is_explicit_and_default_repeatable(self):
        t = TurtleBotAdapter.__new__(TurtleBotAdapter)
        mesh = SimpleNamespace(color=None)
        t.sign = SimpleNamespace(root_link=SimpleNamespace(visual_meshes={"mesh": mesh}))
        t.initial_color = [.2, .8, .1]
        t.set_variant("red")
        self.assertGreater(mesh.color[0], mesh.color[1])
        for _ in range(4):
            t.set_variant("default")
            self.assertEqual(mesh.color, t.initial_color)
        with self.assertRaises(ValueError):
            t.set_variant("cycle")

    def test_turtlebot_motion_never_replays_previous_reading(self):
        t = TurtleBotAdapter.__new__(TurtleBotAdapter)
        t.step_count, t.reading, t.sample = 9, "red", 7
        t.speed = t.angular = 0.
        t.home = [0., 0.]
        t.base_pose = lambda: ([0., 0., 0.], 0.)
        t.drive = lambda point: iter(())
        self.assertEqual(run(t.execute_skill("return_home", {})), {"parked": True})

    def test_franka_local_withdraw_is_distinct_from_parking(self):
        module = adapter_module("franka")
        f = module.FrankaAdapter.__new__(module.FrankaAdapter)
        f.objects = {"jar": body("jar", [.5, .2, .6], [.06, .06, .12]), "bench": object()}
        f.surface = lambda name: np.array([.5, .2, .5])
        f.local = lambda point: point
        f.tip = lambda: np.array([.5, .2, .6])
        f.transit = f.release = f.wait = lambda *args, **kwargs: iter(())
        phases = []
        f.move = lambda point, phase, **kwargs: phases.append(phase) or iter(())
        f.retract = MagicMock()
        f.holding = lambda obj: True
        f.status = lambda: {"retracted": False}
        self.assertEqual(run(f.place("jar", "bench"))["placed_on"], "bench")
        self.assertIn("withdraw", phases)
        f.retract.assert_not_called()
