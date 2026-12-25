"""Restore the warmed Stretch workstation in the existing simulation process.

Both capture and restore run on the simulator thread. The snapshot covers the one
service scene. The service's request history and skill-step counter are monotonic.
"""
import copy
import math

from robot.props import FIXTURE_NAMES, INITIAL_TABLES, read_prop_relations


# Two observations after real 30 Hz control steps distinguish a loaded transform
# from a supported object with refreshed PhysX contacts and gravity.
SETTLE_STEPS = 12
CHECK_STEPS = (8, SETTLE_STEPS)
LIMITS = {
    **{f"{name}_position_error_m": .001 for name in FIXTURE_NAMES},
    **{f"{name}_rotation_error_rad": .01 for name in FIXTURE_NAMES},
    "base_position_error_m": .025,
    "base_rotation_error_rad": .10,
    **{f"{name}_position_error_m": .015 for name in INITIAL_TABLES},
    **{f"{name}_rotation_error_rad": .15 for name in INITIAL_TABLES},
    "prismatic_joint_error_m": .012,
    "revolute_joint_error_rad": .12,
    "prismatic_velocity_error_m_s": .07,
    "revolute_velocity_error_rad_s": .45,
    "base_linear_velocity_error_m_s": .07,
    "base_angular_velocity_error_rad_s": .20,
    **{f"{name}_linear_velocity_error_m_s": .04 for name in INITIAL_TABLES},
    **{f"{name}_angular_velocity_error_rad_s": .20 for name in INITIAL_TABLES},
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


class SceneReset:
    """Owned baseline and post-physics verification for a single live service scene."""

    @classmethod
    def capture(cls, env, adapter):
        """Call once after the normal open-hand warmup, before accepting commands."""
        return cls(env, adapter)

    def __init__(self, env, adapter):
        self.env, self.adapter, self.robot = env, adapter, adapter.robot
        self.props = {name: adapter.resolve(name) for name in INITIAL_TABLES}
        self.can = self.props["can"]
        self.fixtures = {name: adapter.resolve(name) for name in FIXTURE_NAMES}
        self.tables = {table: self.fixtures[table] for table in dict.fromkeys(INITIAL_TABLES.values())}
        self.joint_names = list(self.robot.joints)
        unit_map = {"PrismaticJoint": "m", "RevoluteJoint": "rad"}
        self.units = [unit_map[self.robot.joints[n].joint_type] for n in self.joint_names]
        self.head_target = _owned(adapter.head_target)
        self.arm_target = _owned(adapter.q)
        self.grip_target = float(adapter.grip)
        self.baseline = self._measure()
        checks, _ = self._check(self.baseline)
        bad = [name for name, passed in checks.items() if not passed]
        if bad:
            raise ValueError("Invalid warmed scene baseline: " + ", ".join(bad))
        # The registry contains each body, articulated DOFs/velocities, object states
        # and the Robot controller_groups used by 3.9.1 to restore controller goals.
        self._scene_state = _owned(env.scene.dump_state(serialized=False))

    def _measure(self):
        r, arm = self.robot, self.adapter.arm
        # These four read-only slots are the sticky state in OG 3.9.1. During
        # its release window is_grasping is already FALSE with a tracked object.
        sticky = {a: {"constraint_present": r._ag_obj_constraints[a] is not None,
                      "constraint_parameters_present": r._ag_obj_constraint_params[a] is not None,
                      "tracked_object_present": r._ag_obj_in_hand[a] is not None,
                      "pending_release": r._ag_release_counter[a] is not None} for a in r.arm_names}
        relations = {name: read_prop_relations(obj, self.tables, self.fixtures["trash_bin"])
                     for name, obj in self.props.items()}
        supported = {f"{name}_on_{table}": table in relations[name]["on_tables"]
                     for name, table in INITIAL_TABLES.items()}
        return {"base": _body(r), **{name: _body(obj) for name, obj in self.props.items()}, **supported,
                **{name: _pose(obj) for name, obj in self.fixtures.items()},
                "joint_positions": _numbers(r.get_joint_positions()), "joint_velocities": _numbers(r.get_joint_velocities()),
                "grasp_any": r.is_grasping(arm=arm).name, "grasp_can": r.is_grasping(arm=arm, candidate_obj=self.can).name,
                "sticky": sticky, "can_on_source_table": supported["can_on_blue_table"],
                "can_inside_trash_bin": relations["can"]["inside_trash_bin"],
                "can_on_target_table": "brown_table" in relations["can"]["on_tables"],
                "head_target_rad": _numbers(self.adapter.head_target),
                "arm_target": _numbers(self.adapter.q), "gripper_target": float(self.adapter.grip),
                "base_command": _numbers(self.adapter.base_cmd)}

    def _check(self, now):
        ref = self.baseline
        metrics = {}
        for name in ("base", *INITIAL_TABLES, *FIXTURE_NAMES):
            a, b = ref[name], now[name]
            metrics[name + "_position_error_m"] = math.dist(a["xyz_m"], b["xyz_m"])
            metrics[name + "_rotation_error_rad"] = _rotation_error(a["quat_xyzw"], b["quat_xyzw"])
        for name in ("base", *INITIAL_TABLES):
            a, b = ref[name], now[name]
            for velocity, unit in (("linear", "m_s"), ("angular", "rad_s")):
                key = velocity + "_velocity_" + unit
                metrics[name + "_" + velocity + "_velocity_error_" + unit] = math.dist(a[key], b[key])
        for unit, group in (("m", "prismatic"), ("rad", "revolute")):
            pos_err, vel_err = [], []
            for i, kind in enumerate(self.units):
                if kind != unit:
                    continue
                dp = now["joint_positions"][i] - ref["joint_positions"][i]
                pos_err.append(abs(math.remainder(dp, math.tau) if unit == "rad" else dp))
                vel_err.append(abs(now["joint_velocities"][i] - ref["joint_velocities"][i]))
            metrics[group + "_joint_error_" + unit] = max(pos_err, default=0.)
            metrics[group + "_velocity_error_" + unit + "_s"] = max(vel_err, default=0.)
        checks = {name: metrics[name] <= limit for name, limit in LIMITS.items()}
        metrics["base_tilt_rad"] = _tilt(now["base"]["quat_xyzw"])
        for name, table in INITIAL_TABLES.items():
            key = f"{name}_on_{table}"
            checks[key] = now[key]
        checks.update({"robot_upright": metrics["base_tilt_rad"] <= UPRIGHT_TOLERANCE_RAD,
                       "gripper_empty": now["grasp_any"] == "FALSE" and now["grasp_can"] == "FALSE",
                       "sticky_cleared": all(not any(s.values()) for s in now["sticky"].values()),
                       "can_on_source_table": now["can_on_source_table"],
                       "can_outside_trash_bin": not now["can_inside_trash_bin"],
                       "can_off_target_table": not now["can_on_target_table"],
                       "head_target_restored": now["head_target_rad"] == _numbers(self.head_target),
                       "arm_target_restored": now["arm_target"] == _numbers(self.arm_target),
                       "gripper_target_open": now["gripper_target"] == self.grip_target and self.grip_target > 0.,
                       "base_command_zero": all(v == 0. for v in now["base_command"])})
        return checks, metrics

    def restore(self):
        """Release, restore, settle and verify. A failed verification returns success=False."""
        report = {"success": False, "settle_control_steps": 0, "checks": {}, "checkpoints": [],
                  "joint_names": list(self.joint_names), "joint_units": list(self.units),
                  "limits": {**LIMITS, "base_tilt_rad": UPRIGHT_TOLERANCE_RAD},
                  "baseline": copy.deepcopy(self.baseline)}
        stage = "restore_adapter_targets"
        try:
            a = self.adapter
            a.current_skill = a.current_skill_id = a.phase = a.nav_goal = None
            a.head_target = _owned(self.head_target)
            a.q, a.grip, a.base_cmd = _owned(self.arm_target), self.grip_target, (0., 0.)
            stage = "release_assisted_grasp"
            for arm in self.robot.arm_names:
                self.robot.release_grasp_immediately(arm=arm)
            stage = "load_scene_state"
            self.env.scene.load_state(state=_owned(self._scene_state), serialized=False)
            stage = "settle_and_measure"
            for step in range(1, SETTLE_STEPS + 1):
                # Idle controls reapply all startup motor targets in the normal runtime.
                # Direct env.step keeps these administrative steps out of skill events.
                self.env.step(a.command())
                report["settle_control_steps"] = step
                if step in CHECK_STEPS:
                    measured = self._measure()
                    checks, metrics = self._check(measured)
                    report["checkpoints"].append({"control_step": step, "checks": checks, "metrics": metrics})
                    report["after"] = measured
            report["checks"] = {name: all(cp["checks"][name] for cp in report["checkpoints"]) for name in checks}
            report["failed_checks"] = [k for k, passed in report["checks"].items() if not passed]
            report["success"] = not report["failed_checks"]
        except Exception as exc:
            report["failure_stage"] = stage
            report["error"] = f"{type(exc).__name__}: {exc}"
        return report


class FleetReset:
    """One warmed scene dump, one restore, and checks on each robot and object."""

    def __init__(self, world, scene):
        self.world, self.scene = world, scene
        self.targets = {}
        for rid, adapter in world.adapters.items():
            if hasattr(adapter, "capture_controls"):
                self.targets[rid] = _owned(adapter.capture_controls())
            else:
                self.targets[rid] = {name: _owned(getattr(adapter, name))
                                     for name in ("q", "grip", "head_target", "base_cmd", "nav_goal")
                                     if hasattr(adapter, name)}
        self.baseline = self._sample()
        bad = self._failed(self.baseline)
        if bad:
            raise ValueError(f"Invalid warmed scene baseline: {bad}")
        self.saved = _owned(world.env.scene.dump_state(serialized=False))

    def _sample(self):
        robots = {}
        for rid, a in self.world.adapters.items():
            r = a.robot
            sticky = ("_ag_obj_constraints", "_ag_obj_constraint_params", "_ag_obj_in_hand", "_ag_release_counter")
            robots[rid] = {**_body(r), "joints": _numbers(r.get_joint_positions()),
                           "speeds": _numbers(r.get_joint_velocities()),
                           "empty": all(r.is_grasping(arm=arm).name == "FALSE"
                                        and all(getattr(r, key)[arm] is None for key in sticky)
                                        for arm in r.arm_names)}
        return {"robots": robots, "objects": {o["id"]: o for o in self.world.measure()}}

    def _failed(self, now):
        bad = []
        for rid, current in now["robots"].items():
            a = self.world.adapters[rid]
            base = self.baseline["robots"][rid]
            if not current["empty"] or a.grip <= 0 or any(getattr(a, "base_cmd", ())):
                bad.append(rid + ".idle")
            if (_tilt(current["quat_xyzw"]) > UPRIGHT_TOLERANCE_RAD or
                    _rotation_error(current["quat_xyzw"], base["quat_xyzw"]) > LIMITS["base_rotation_error_rad"]):
                bad.append(rid + ".orientation")
            for name, key in (("xyz_m", "base_position_error_m"),
                              ("linear_velocity_m_s", "base_linear_velocity_error_m_s"),
                              ("angular_velocity_rad_s", "base_angular_velocity_error_rad_s")):
                if math.dist(current[name], base[name]) > LIMITS[key]:
                    bad.append(rid + "." + name)
            for i, (name, joint) in enumerate(a.robot.joints.items()):
                rev = joint.joint_type == "RevoluteJoint"
                delta = current["joints"][i] - base["joints"][i]
                error = abs(math.remainder(delta, math.tau) if rev else delta)
                speed = abs(current["speeds"][i] - base["speeds"][i])
                if (error > LIMITS["revolute_joint_error_rad" if rev else "prismatic_joint_error_m"]
                        or speed > LIMITS["revolute_velocity_error_rad_s" if rev else "prismatic_velocity_error_m_s"]):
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
            for relation, target in spec["initial_relations"].items():
                if target not in obj[relation]:
                    bad.append(f"{name}.{relation}.{target}")
        return bad

    def restore(self):
        for rid, adapter in self.world.adapters.items():
            adapter.current_skill = adapter.current_skill_id = adapter.phase = None
            state = _owned(self.targets[rid])
            if hasattr(adapter, "restore_controls"):
                adapter.restore_controls(state)
            else:
                for name, value in state.items():
                    setattr(adapter, name, value)
            for arm in adapter.robot.arm_names:
                adapter.robot.release_grasp_immediately(arm=arm)
        self.world.env.scene.load_state(state=_owned(self.saved), serialized=False)
        checks = []
        for i in range(1, SETTLE_STEPS + 1):
            self.world.idle()
            if i in CHECK_STEPS:
                checks.append({"step": i, "failed_checks": self._failed(self._sample())})
        return {"success": not any(row["failed_checks"] for row in checks), "checkpoints": checks}
