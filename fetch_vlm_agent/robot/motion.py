"""Fetch horizontal grasp IK (calibrated for the OG Fetch 1.0 arm)."""
import math

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation


# The seven revolute axes are expressed in the preceding joint frame. The
# wrist link to the USD eef_link is 166.45 mm along the wrist's X axis.
AXES = np.eye(3)[[2, 1, 0, 1, 0, 1, 0]]
LENGTHS = (.117, 0., .219 + .133, 0., .197 + .1245, 0., .1385 + .16645)
LIMITS = ([-1.57, -1.20, -6.1, -2.22, -6.1, -2.13, -6.1],
          [1.57, 1.50, 6.1, 2.22, 6.1, 2.13, 6.1])
LIFT = .31


def forward(q, lift=LIFT):
    tip, rotation = np.array([.03265, 0., .78601 + lift]), np.eye(3)
    for step, length in zip(Rotation.from_rotvec(AXES * np.asarray(q)[:, None]).as_matrix(), LENGTHS):
        rotation = rotation @ step
        tip += length * rotation[:, 0]
    return tip, rotation


def solve(seed, point, lift=LIFT):
    """Minimise XYZ and angular error, preferring the current elbow branch."""
    def error(q):
        tip, rotation = forward(q, lift)
        return np.r_[tip - point, .35 * Rotation.from_matrix(rotation).as_rotvec(), .002 * (q - seed)]

    result = least_squares(error, np.clip(seed, *LIMITS), bounds=LIMITS, max_nfev=48)
    if np.linalg.norm(result.fun[:3]) > .002 or np.linalg.norm(result.fun[3:6]) > .005:
        raise ValueError(f"Fetch side grasp unreachable at {point}")
    return result.x


def segment(seed, point, lift=LIFT):
    start = forward(seed, lift)[0]
    count = max(1, math.ceil(np.linalg.norm(start - point) / .016))
    for target in np.linspace(start, point, count + 1)[1:]:
        goal = solve(seed, target, lift)
        if max(abs(goal - seed)) > .38:
            raise ValueError(f"Fetch IK discontinuity near {target}")
        yield goal
        seed = goal


def door_state(joint_position):
    """The unpowered door slides left from 0 to -250 mm."""
    travel = -float(joint_position)
    if not -.005 <= travel <= .255:
        raise RuntimeError(f"Invalid cabinet slide position {travel}")
    return {"door_travel_m": travel, "door_open": travel >= .223, "door_closed": travel <= .012}
