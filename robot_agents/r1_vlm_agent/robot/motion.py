"""Galaxea R1 kinematics. Joint geometry comes from the active simulation URDF."""
from functools import reduce
import math
import xml.etree.ElementTree as ET

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from behavior_runtime.sim.geometry import inside_box


class R1Arm:
    """Pose and axis conventions are relative to torso_link4, not the floor."""

    def __init__(self, urdf, side):
        root = ET.parse(urdf).getroot()
        joints = [root.find(f"joint[@name='{side}_arm_joint{i}']") for i in range(1, 7)]
        self.origins = np.tile(np.eye(4), (6, 1, 1))
        self.axes = np.empty((6, 3))
        for i, joint in enumerate(joints):
            origin = joint.find("origin")
            self.origins[i, :3, :3] = Rotation.from_euler(
                "xyz", np.fromstring(origin.get("rpy", "0 0 0"), sep=" ")).as_matrix()
            self.origins[i, :3, 3] = np.fromstring(origin.get("xyz"), sep=" ")
            self.axes[i] = np.fromstring(joint.find("axis").get("xyz"), sep=" ")
        self.lower, self.upper = np.array([
            [float(j.find("limit").get(k)) for k in ("lower", "upper")] for j in joints]).T
        # USD left/right_arm_link6_*_eef_link_joint.
        self.tip = np.eye(4)
        self.tip[2, 3] = .06

    def fk(self, q):
        rotations = np.tile(np.eye(4), (6, 1, 1))
        rotations[:, :3, :3] = Rotation.from_rotvec(np.asarray(q)[:, None] * self.axes).as_matrix()
        return reduce(np.matmul, self.origins @ rotations) @ self.tip

    def solve(self, seed, target, orientation):
        def residual(q):
            matrix = self.fk(q)
            error = Rotation.from_matrix(matrix[:3, :3].T @ orientation).as_rotvec()
            return np.r_[matrix[:3, 3] - target, .30 * error]

        limits = (self.lower + .01, self.upper - .01)
        result = least_squares(residual, np.clip(seed, *limits), bounds=limits, max_nfev=32)
        if np.linalg.norm(result.fun) > .002 or np.max(abs(result.x - seed)) > .38:
            raise ValueError(f"R1 unreachable or discontinuous wrist pose {target.tolist()}")
        return result.x


def carton_grasp_yaw(quat, dimensions):
    """Align the closing axis with the short face using the nearer symmetric grasp."""
    if min(dimensions[:2]) > .089 or tilt_deg(quat) > 8:
        raise ValueError("Carton too wide or not upright")
    yaw = Rotation.from_quat(quat).as_euler("xyz")[2]
    if dimensions[0] > dimensions[1]:
        yaw += math.pi / 2
    return math.remainder(yaw, math.pi)


def relative_to_box(point, origin, quaternion):
    return Rotation.from_quat(quaternion).inv().apply(np.asarray(point) - origin)


def free_slot(half, occupied):
    """Find a free centreline grasp pose, reserving space for opening the fingers.

    Each obstacle is its measured local X and half width. The three wrist poses
    are calibrated against the rim of the fitted tote, independent of contents.
    """
    dx, dy, dz = half
    if not (0 < dx <= .045 and 0 < dy <= .11 and 0 < dz < .14):
        raise ValueError("Insufficient clearance for object in tote")
    for x in (0., -.143, .143):
        if all(abs(x - center) > dx + width + .035 for center, width in occupied):
            return x
    raise ValueError("No free wrist clearance in tote")


def tilt_deg(quat):
    return math.degrees(math.acos(float(np.clip(1 - 2 * (quat[0] ** 2 + quat[1] ** 2), -1., 1.))))
