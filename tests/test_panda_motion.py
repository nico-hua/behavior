"""Exercise the installed Panda URDF without loading Kit or any GPU."""
from pathlib import Path
import unittest

from behavior_runtime.config import load_scene


ROOT = Path(__file__).resolve().parents[1]
URDF = ROOT / "BEHAVIOR-1K/datasets/omnigibson-robot-assets/models/franka/franka_panda/urdf/franka_panda.urdf"


@unittest.skipUnless(URDF.is_file(), "Requires the OmniGibson Panda asset on the simulation host")
class PandaMotionTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from robot_agents.franka_vlm_agent.robot.motion import PandaIK

        self.ik = PandaIK(URDF)
        self.scene = load_scene(ROOT / "configs/scenes/high_shelf_transfer.yaml")
        self.q = np.array(self.scene.profiles["franka"]["simulation"]["reset_joint_pos"][:7])

    def test_side_grasp_route_and_return(self):
        import numpy as np
        from robot_agents.franka_vlm_agent.robot.motion import SIDE

        origin = np.array(self.scene.robots["franka_1"]["position"])
        shelf, table = (self.scene.objects[k]["simulation"] for k in ("high_shelf", "handoff_table"))
        pick = np.array(self.scene.objects["water_bottle"]["simulation"]["position"]) - origin
        pick[2] = shelf["position"][2] + shelf["scale"][2] / 2 + .087 - origin[2]
        pick[0] -= .011
        drop = np.array(table["position"]) - origin + [-.011, 0., table["scale"][2] / 2 + .093]
        transit = pick + [-.155, 0., .052]
        above = drop + [0., 0., .13]
        home = self.ik.fk(self.q)[:3, 3]
        q = self.q
        for goal in [pick, pick + [0., 0., .052], transit, [transit[0], drop[1], transit[2]],
                     above - [.15, 0., 0.], above, drop, drop - [.16, 0., 0.],
                     [drop[0] - .16, drop[1], home[2]], [drop[0] - .16, home[1], home[2]], home]:
            for q in self.ik.segment(q, goal):
                self.assertTrue(np.all((q > self.ik.lower) & (q < self.ik.upper)))
            pose = self.ik.fk(q)
            np.testing.assert_allclose(pose[:3, 3], goal, atol=.002)
            np.testing.assert_allclose(pose[:3, :3], SIDE, atol=.003)

    def test_ik_rejects_unreachable_waypoint(self):
        with self.assertRaisesRegex(ValueError, "unreachable"):
            self.ik.solve(self.q, [2., 0., 0.])
