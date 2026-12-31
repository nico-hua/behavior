"""Packing workspace, container geometry and the installed R1's calibrated wrist paths."""
from importlib.util import find_spec
from pathlib import Path
import unittest

from behavior_runtime.config import load_scene
from robot_agent.skills import validate_action


ROOT = Path(__file__).resolve().parents[1]
URDF = ROOT / "BEHAVIOR-1K/datasets/omnigibson-robot-assets/models/r1/urdf/r1.urdf"
FLOOR = ROOT / "BEHAVIOR-1K/datasets/behavior-1k-assets/scenes/Rs_int/layout/floor_trav_no_obj_0.png"


class PackingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = load_scene(ROOT / "configs/scenes/collaborative_packing.yaml")

    def test_tote_asset_and_workspace(self):
        self.assertTrue((ROOT / self.scene.objects["blue_tote"]["simulation"]["usd_path"]).is_file())
        for args in ({"object": "water_bottle", "target": "shipping_table"},
                     {"object": "blue_tote", "target": "can_table"}):
            with self.assertRaises(ValueError):
                validate_action(self.scene, "r1", "place_container", args, robot_id="r1_1")

    @unittest.skipUnless(FLOOR.is_file(), "Requires installed Rs_int traversability map")
    def test_supply_and_loaded_tote_lanes_on_walkable_floor(self):
        from PIL import Image

        robot = self.scene.robots["stretch_1"]
        points = [robot["position"][:2]]
        for name in robot["workspace"]["reachable_surfaces"]:
            surface = self.scene.objects[name]
            points.append([x + dx for x, dx in zip(surface["simulation"]["position"],
                                                    surface["approach"]["offset_xy"])])
        # The source map uses one centimetre per pixel, before OG resampling.
        with Image.open(FLOOR) as floor:
            xs = [round(floor.width / 2 + 100 * p[0]) for p in points]
            ys = [round(floor.height / 2 + 100 * p[1]) for p in points]
            lane = floor.crop((min(xs) - 30, min(ys) - 30, max(xs) + 31, max(ys) + 31))
            self.assertEqual(lane.getextrema(), (255, 255))
            # Check the full swept envelope of the loaded workcell as well as
            # Stretch. Near the left floor boundary R1 can tilt under load.
            tables = [self.scene.objects[k]["simulation"] for k in ("packing_table", "shipping_table")]
            xs = [round(floor.width / 2 + 100 * body["position"][0]) for body in tables]
            y = round(floor.height / 2 + 100 * tables[0]["position"][1])
            swept = floor.crop((min(xs) - 55, y - 20, max(xs) + 56, y + 90))
            self.assertEqual(swept.getextrema(), (255, 255))

    @unittest.skipUnless(find_spec("scipy"), "Requires the simulation math stack")
    def test_tote_wall_clearance_and_relative_frame(self):
        from robot_agents.r1_vlm_agent.robot.motion import inside_box
        center = [1., 2., .59]
        half = [.032, .032, .094]
        # Rotated ninety degrees. The long axis now runs along world Y.
        q = [0, 0, .70710678, .70710678]
        self.assertTrue(inside_box([1., 2.14, .616], half, center, q))
        self.assertFalse(inside_box([1.11, 2., .616], half, center, q))
        self.assertFalse(inside_box([1., 2., .49], half, center, q))
        self.assertFalse(inside_box([1., 2., .79], half, center, q))

    @unittest.skipUnless(URDF.is_file(), "Requires installed OmniGibson R1 asset")
    def test_grasp_rotated_cookie_box(self):
        import numpy as np
        from scipy.spatial.transform import Rotation
        from robot_agents.r1_vlm_agent.robot.motion import R1Arm, carton_grasp_yaw

        dims = self.scene.objects["cookie_box"]["simulation"]["bounding_box"]
        joints = self.scene.profiles["r1"]["simulation"]["reset_joint_pos"]
        angle = joints[6]
        origin = np.array([-.032845 + .1 * np.sin(angle), 0., .005 + .04165 + .301 + .7 * np.cos(angle) + .12474])
        arm = R1Arm(URDF, "right")
        down = np.diag([1., -1., -1.])
        hover = np.array([.585, -.25, .869]) - origin
        start = arm.solve(np.asarray(joints[11:22:2]), hover, down)
        for degrees in (57.28, -57.28, 147., -89., 90.):
            box = Rotation.from_euler("z", degrees, degrees=True)
            yaw = carton_grasp_yaw(box.as_quat(), dims)
            self.assertLessEqual(abs(yaw), np.pi / 2)
            orientation = Rotation.from_euler("z", yaw).as_matrix() @ down
            q = start.copy()
            q[-1] -= yaw
            np.testing.assert_allclose(arm.fk(q)[:3, :3], orientation, atol=.003)
            for z in np.linspace(.869, .576, 25):
                q = arm.solve(q, np.array([.585, -.25, z]) - origin, orientation)
            np.testing.assert_allclose(arm.fk(q)[:3, 3] + origin, [.585, -.25, .576], atol=.002)
        with self.assertRaises(ValueError):
            carton_grasp_yaw(Rotation.from_euler("x", 45, degrees=True).as_quat(), dims)
        with self.assertRaises(ValueError):
            carton_grasp_yaw([0., 0., 0., 1.], [.15, .12, .11])

    @unittest.skipUnless(URDF.is_file(), "Requires installed OmniGibson R1 asset")
    def test_downward_grasps_and_bimanual_lift(self):
        import numpy as np
        from robot_agents.r1_vlm_agent.robot.motion import R1Arm

        joints = self.scene.profiles["r1"]["simulation"]["reset_joint_pos"]
        # The USD lifts the URDF's base 41.65 mm to zero the wheel contact plane.
        angle = joints[6]
        z = self.scene.robots["r1_1"]["position"][2] + .04165
        origin = np.array([-.032845 + .1 * np.sin(angle), 0., z + .301 + .7 * np.cos(angle) + .12474])
        down = np.diag([1., -1., -1.])
        for index, arm in enumerate(("left", "right")):
            ik = R1Arm(URDF, arm)
            q = np.asarray(joints[10 + index:22:2])
            for lateral, height in [(.25, .865), (.25, .561), (.25, .865), (.274, .865),
                                    (.274, .632), (.274, .722), (.274, .632)]:
                target = np.array([.585, lateral * (1 - 2 * index), height]) - origin
                for point in np.linspace(ik.fk(q)[:3, 3], target, 14)[1:]:
                    q = ik.solve(q, point, down)
                np.testing.assert_allclose(ik.fk(q)[:3, 3], target, atol=.002)
                np.testing.assert_allclose(ik.fk(q)[:3, :3], down, atol=.003)
