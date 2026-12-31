"""Restore a warmed fleet snapshot on the simulation thread."""
import copy
import math


# Two observations after real 30 Hz control steps distinguish a loaded transform
# from a supported object with refreshed PhysX contacts and gravity.
SETTLE_STEPS = 12
CHECK_STEPS = (8, SETTLE_STEPS)
ROBOT_LIMITS = {
    "base_position_error_m": .025,
    "base_rotation_error_rad": .10,
    "prismatic_joint_error_m": .012,
    "revolute_joint_error_rad": .12,
    "prismatic_velocity_error_m_s": .07,
    "revolute_velocity_error_rad_s": .45,
    "base_linear_velocity_error_m_s": .07,
    "base_angular_velocity_error_rad_s": .20,
}
UPRIGHT_TOLERANCE_RAD = math.radians(12.)


def _owned(value):
    # OG's nonserialized state can include live tensor views (e.g. root velocities).
    if hasattr(value, "detach") and hasattr(value, "clone"):
        return value.detach().clone()
    if isinstance(value, dict):
        return {k: _owned(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_owned(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_owned(v) for v in value)
    return copy.deepcopy(value)


def _numbers(value):
    values = [float(v) for v in (value.tolist() if hasattr(value, "tolist") else value)]
    if not all(math.isfinite(v) for v in values):
        raise ValueError("Non-finite physical state")
    return values


def _pose(obj):
    xyz, quat = obj.get_position_orientation()
    q = _numbers(quat)
    if len(q) != 4 or math.hypot(*q) < 1e-8:
        raise ValueError("Invalid orientation quaternion")
    return {"xyz_m": _numbers(xyz), "quat_xyzw": q}


def _body(obj):
    return {**_pose(obj), "linear_velocity_m_s": _numbers(obj.get_linear_velocity()),
            "angular_velocity_rad_s": _numbers(obj.get_angular_velocity())}


def _unit_quat(q):
    n = math.hypot(*q)
    return [v / n for v in q]


def _rotation_error(a, b):
    dot = abs(sum(x * y for x, y in zip(_unit_quat(a), _unit_quat(b))))
    return 2. * math.acos(min(1., dot))


def _tilt(q):
    x, y, _, _ = _unit_quat(q)
    return math.acos(max(-1., min(1., 1. - 2. * (x*x + y*y))))


def grasp_constraints(robot):
    """OG can report an empty hand while a sticky grasp is still releasing."""
    return {
        arm: {
            "constraint_present": robot._ag_obj_constraints[arm] is not None,
            "constraint_parameters_present": robot._ag_obj_constraint_params[arm] is not None,
            "tracked_object_present": robot._ag_obj_in_hand[arm] is not None,
            "pending_release": robot._ag_release_counter[arm] is not None,
        }
        for arm in getattr(robot, "_ag_obj_constraints", {})
    }


class FleetReset:
    """One warmed scene dump, one restore, and checks on each robot and object."""

    def __init__(self, world, scene):
        self.world, self.scene = world, scene
        # Adapter-owned control targets are separate from the simulator's scene state.
        self.targets = {rid: _owned(adapter.capture_controls()) for rid, adapter in world.adapters.items()}
        self.baseline = self._sample()
        bad = self._failed(self.baseline)
        if bad:
            raise ValueError(f"Invalid warmed scene baseline: {bad}")
        self.saved = _owned(world.env.scene.dump_state(serialized=False))

    def _sample(self):
        robots = {}
        for rid, a in self.world.adapters.items():
            r = a.robot
            sticky = grasp_constraints(r)
            robots[rid] = {**_body(r), "joints": _numbers(r.get_joint_positions()),
                           "speeds": _numbers(r.get_joint_velocities()),
                           "empty": all(r.is_grasping(arm=arm).name == "FALSE"
                                        and not any(constraints.values())
                                        for arm, constraints in sticky.items())}
        return {"robots": robots, "objects": {o["id"]: o for o in self.world.measure()}}

    def _failed(self, now):
        bad = []
        for rid, current in now["robots"].items():
            a = self.world.adapters[rid]
            base = self.baseline["robots"][rid]
            if not current["empty"] or not a.controls_idle():
                bad.append(rid + ".idle")
            if (_tilt(current["quat_xyzw"]) > UPRIGHT_TOLERANCE_RAD or
                    _rotation_error(current["quat_xyzw"], base["quat_xyzw"]) > ROBOT_LIMITS["base_rotation_error_rad"]):
                bad.append(rid + ".orientation")
            for name, key in (("xyz_m", "base_position_error_m"),
                              ("linear_velocity_m_s", "base_linear_velocity_error_m_s"),
                              ("angular_velocity_rad_s", "base_angular_velocity_error_rad_s")):
                if math.dist(current[name], base[name]) > ROBOT_LIMITS[key]:
                    bad.append(rid + "." + name)
            for i, (name, joint) in enumerate(a.robot.joints.items()):
                rev = joint.joint_type == "RevoluteJoint"
                delta = current["joints"][i] - base["joints"][i]
                error = abs(math.remainder(delta, math.tau) if rev else delta)
                speed = abs(current["speeds"][i] - base["speeds"][i])
                if (error > ROBOT_LIMITS["revolute_joint_error_rad" if rev else "prismatic_joint_error_m"]
                        or speed > ROBOT_LIMITS["revolute_velocity_error_rad_s" if rev else "prismatic_velocity_error_m_s"]):
                    bad.append(rid + "." + name)
        for name, spec in self.scene.objects.items():
            obj = now["objects"][name]
            ref = self.baseline["objects"][name]
            fixed = spec.get("simulation", {}).get("fixed_base", False)
            if math.dist(obj["position_m"], ref["position_m"]) > (.001 if fixed else .015):
                bad.append(name + ".position")
            if "orientation_xyzw" in obj and _rotation_error(
                    obj["orientation_xyzw"], ref["orientation_xyzw"]) > (.01 if fixed else .15):
                bad.append(name + ".orientation")
            for relation in ("on", "inside"):
                target = spec["initial_relations"].get(relation)
                measured = set(obj.get(relation, []))
                if target and target not in measured:
                    bad.append(f"{name}.{relation}.{target}")
                elif measured != set(ref.get(relation, [])):
                    bad.append(f"{name}.{relation}")
            if obj.get("held_by") is not None:
                bad.append(f"{name}.held_by")
            if "joint_positions" in ref and math.dist(
                    _numbers(obj["joint_positions"]), _numbers(ref["joint_positions"])) > .02:
                bad.append(f"{name}.joints")
        return bad

    def restore(self, *, after_load=None):
        for rid, adapter in self.world.adapters.items():
            adapter.current_skill = adapter.current_skill_id = adapter.phase = None
            adapter.step_count = 0
            adapter.restore_controls(_owned(self.targets[rid]))
            for arm in getattr(adapter.robot, "_ag_obj_constraints", {}):
                adapter.robot.release_grasp_immediately(arm=arm)
        self.world.env.scene.load_state(state=_owned(self.saved), serialized=False)
        if after_load:
            after_load()
        checks = []
        for i in range(1, SETTLE_STEPS + 1):
            self.world.idle()
            if i in CHECK_STEPS:
                checks.append({"step": i, "failed_checks": self._failed(self._sample())})
        return {"success": not any(row["failed_checks"] for row in checks), "checkpoints": checks}
