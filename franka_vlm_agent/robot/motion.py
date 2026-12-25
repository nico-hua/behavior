"""Position and orientation constrained side grasps for the Panda parallel hand."""
from functools import reduce
import math
import xml.etree.ElementTree as ET

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation


# In the workcell frame: +Z of the hand points forward, fingers close on Y.
SIDE = np.array([[0., 0., 1.], [0., 1., 0.], [-1., 0., 0.]])


class PandaIK:
    """Read geometry and joint limits from the same URDF as the simulated robot."""

    def __init__(self, urdf_path):
        joints = {j.get("name"): j for j in ET.parse(urdf_path).getroot().findall("joint")}
        arm = [joints[f"panda_joint{i}"] for i in range(1, 8)]
        self.origins = np.tile(np.eye(4), (8, 1, 1))
        for i, joint in enumerate([*arm, joints["panda_hand_joint"]]):
            origin = joint.find("origin")
            self.origins[i, :3, :3] = Rotation.from_euler(
                "xyz", np.fromstring(origin.get("rpy", "0 0 0"), sep=" ")).as_matrix()
            self.origins[i, :3, 3] = np.fromstring(origin.get("xyz"), sep=" ")
        # The USD eef_link lies 105 mm along panda_hand Z.
        self.origins[-1, :3, 3] += .105 * self.origins[-1, :3, 2]
        self.lower, self.upper = np.array([
            [float(j.find("limit").get(k)) for k in ("lower", "upper")] for j in arm]).T

    def fk(self, q):
        rotation = np.tile(np.eye(4), (7, 1, 1))
        c, s = np.cos(q), np.sin(q)
        rotation[:, 0, 0] = rotation[:, 1, 1] = c
        rotation[:, 0, 1], rotation[:, 1, 0] = -s, s
        return reduce(np.matmul, self.origins[:7] @ rotation) @ self.origins[-1]

    def solve(self, seed, target):
        target = np.asarray(target, dtype=float)
        if target.shape != (3,) or not np.all(np.isfinite(target)):
            raise ValueError("Expected a finite XYZ vector in the Panda base frame")

        def error(q):
            pose = self.fk(q)
            delta = Rotation.from_matrix(pose[:3, :3].T @ SIDE).as_rotvec()
            return np.r_[pose[:3, 3] - target, .35 * delta, .002 * (q - seed)]

        limits = (self.lower + .04, self.upper - .04)
        result = least_squares(error, np.clip(seed, *limits), bounds=limits,
                               max_nfev=45, ftol=1e-7, gtol=1e-7)
        if np.linalg.norm(result.fun[:3]) > .002 or np.linalg.norm(result.fun[3:6]) > .005:
            raise ValueError(f"Panda side grasp unreachable at {target.tolist()}")
        return result.x

    def segment(self, seed, target, *, spacing=.015):
        target = np.asarray(target, dtype=float)
        start = self.fk(seed)[:3, 3]
        n = max(1, math.ceil(np.linalg.norm(target - start) / spacing))
        for point in np.linspace(start, target, n + 1)[1:]:
            goal = self.solve(seed, point)
            if np.max(np.abs(goal - seed)) > .35:
                raise ValueError(f"Discontinuous IK near {point.tolist()}")
            yield goal
            seed = goal
