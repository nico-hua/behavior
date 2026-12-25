"""Stretch controller backend for configured workstations."""
from collections import deque
import math

import numpy as np
import torch

import omnigibson as og
from omnigibson.controllers.controller_base import IsGraspingState

from robot.props import (
    FIXTURE_NAMES, INITIAL_TABLES, TABLE_ALIASES, grasp_height, navigation_station, table_drop_point,
)


# Absolute head angles calibrated on the Rs_int Stretch with the arm retracted.
GRIPPER_VIEW_DEG = {"pan_deg": -90., "tilt_deg": -65.}


def xyz(tensor):
    return tensor.detach().cpu().numpy().astype(float, copy=False)


def wrap(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


class WorkstationEnvironment(og.Environment):
    def _load_robots(self):
        # In 3.9.1 USDObject's material builder lacks a USD edit boundary.
        # Mesh binding already supplies its own, so material definition is scoped separately.
        import omnigibson.lazy as lazy
        configs = self.robots_config
        materials = [cfg.pop("link_physics_materials", None) for cfg in configs]
        try:
            super()._load_robots()
        finally:
            for cfg, links in zip(configs, materials):
                if links:
                    cfg["link_physics_materials"] = links
        for cfg, links in zip(configs, materials):
            robot = self.scene.object_registry("name", cfg["name"])
            for link_name, properties in (links or {}).items():
                name = link_name + "_physics_mat"
                with og.sim.editing_usd():
                    mat = lazy.isaacsim.core.api.materials.physics_material.PhysicsMaterial(
                        prim_path=f"{robot.prim_path}/Looks/{name}", name=name, **properties)
                for mesh in robot.links[link_name].collision_meshes.values():
                    mesh.apply_physics_material(mat)


class StretchAdapter:
    """A differential drive and a horizontal telescopic arm, controlled at 30 Hz."""

    def __init__(self, env, robot=None, scene=None):
        self.env = env
        self.robot = env.robots[0] if robot is None else robot
        self.stations = scene.by_role("navigation_station") if scene else None
        self.approaches = {k: scene.objects[k].get("approach", {}) for k in self.stations or ()}
        self.obstacles = (set(scene.by_role("graspable")) | set(scene.by_role("obstacle"))
                          if scene else INITIAL_TABLES)
        self.robot_id = self.robot.name
        self.arm = self.robot.default_arm
        self.arm_idx = self.robot.arm_control_idx[self.arm]
        self.finger_idx = self.robot.gripper_control_idx[self.arm]
        self.head_idx = self.robot.camera_control_idx
        self.head_target = torch.zeros(2, dtype=torch.float32)
        self.ctrl = self.robot.controller_action_idx
        names = scene.objects if scene else (*INITIAL_TABLES, *FIXTURE_NAMES)
        self.objects = {n: env.scene.object_registry("name", n) for n in names}
        self.step_count = 0
        self.current_skill = self.current_skill_id = self.phase = None
        self.nav_goal = None
        self.observe_step = None
        self.q = self.robot.get_joint_positions()[self.arm_idx].clone()
        self.q[1:5] = 0
        self.q[5:] = 0
        self.grip = 1.0
        self.base_cmd = (0.0, 0.0)

    def resolve(self, name):
        if self.stations is None and isinstance(name, str):
            name = TABLE_ALIASES.get(name, name)
        if not isinstance(name, str) or name not in self.objects:
            raise ValueError(f"Unknown object {name!r}; configured objects: {list(self.objects)}")
        return self.objects[name]

    def holding(self, obj=None):
        return self.robot.is_grasping(self.arm, candidate_obj=obj) == IsGraspingState.TRUE

    def command(self, speed=0.0, angular=0.0):
        action = torch.zeros(self.robot.action_dim, dtype=torch.float32)
        self.base_cmd = (float(speed), float(angular))
        action[self.ctrl["base"]] = torch.tensor(self.base_cmd)
        action[self.ctrl["camera"]] = self.head_target
        action[self.ctrl["arm_" + self.arm]] = self.q
        action[self.ctrl["gripper_" + self.arm]] = self.grip
        return action

    def step(self, action):
        self.env.step(action)
        return self.after_step()

    def after_step(self):
        """Measure only after the shared simulation clock has applied the action."""
        self.step_count += 1
        if self.observe_step is not None:
            self.observe_step(self)
        joints = self.robot.get_joint_positions()
        return {"step": self.step_count, "phase": self.phase,
                "head_target_rad": self.head_target.tolist(),
                "head_joint_positions": joints[self.head_idx].tolist(),
                "head_joint_velocities": self.robot.get_joint_velocities()[self.head_idx].tolist(),
                "arm_joint_positions": joints[self.arm_idx].tolist(),
                "gripper_joint_positions": joints[self.finger_idx].tolist(),
                "base_command": list(self.base_cmd), "gripper_command": self.grip}

    def hold_position(self):
        """Brake the base and hold measured arm/head positions with the current grasp."""
        return self.step(self.hold_command())

    def hold_command(self):
        joints = self.robot.get_joint_positions()
        self.q = joints[self.arm_idx].detach().clone()
        self.head_target = joints[self.head_idx].detach().cpu().clone()
        self.nav_goal = None
        return self.command()

    def base_pose(self):
        pos, quat = self.robot.get_position_orientation()
        x, y, z, w = quat.tolist()
        return xyz(pos), math.atan2(2*(w*z + x*y), 1-2*(y*y + z*z))

    def pinch(self):
        # Stretch's finger pivots flank the wrist. The working region lies
        # 13.5 cm along the telescoping direction with all wrist joints at zero.
        pivots = [xyz(link.get_position_orientation()[0]) for link in self.robot.finger_links[self.arm]]
        _, yaw = self.base_pose()
        return np.mean(pivots, axis=0) + .135 * np.array([math.sin(yaw), -math.cos(yaw), 0.])

    def phase_at(self, text):
        self.phase = text
        print(f"CONTROL step={self.step_count} skill={self.current_skill} phase={text}", flush=True)

    def wait(self, count):
        for _ in range(count):
            yield self.command()

    def look(self, angles):
        """Move to absolute head joint angles, preserving any omitted setpoint."""
        goal = self.head_target.clone()
        for axis, key in enumerate(("pan_deg", "tilt_deg")):
            if key in angles:
                goal[axis] = math.radians(angles[key])
        self.phase_at("aim_head")
        # The model specifies a 1 rad/s limit. Ramp below it at the service's 30 Hz.
        max_delta = .8 / 30.
        # PhysX can report a noisy instantaneous velocity even for a stationary
        # articulation. Verify stability over five actual control intervals.
        recent = deque(maxlen=6)
        for _ in range(300):
            delta = goal - self.head_target
            if float(delta.abs().max()) <= max_delta:
                self.head_target = goal
            else:
                self.head_target = self.head_target + delta.clamp(-max_delta, max_delta)
            yield self.command()
            measured = self.robot.get_joint_positions()[self.head_idx].detach().cpu()
            at_goal = torch.equal(self.head_target, goal) and float((goal - measured).abs().max()) < math.radians(1.)
            if not at_goal:
                recent.clear()
                continue
            recent.append(measured.tolist())
            if len(recent) == recent.maxlen and all(max(v)-min(v) < math.radians(.3) for v in zip(*recent)):
                pan, tilt = torch.rad2deg(measured).tolist()
                return {"pan_deg": pan, "tilt_deg": tilt,
                        "target_pan_deg": math.degrees(goal[0].item()),
                        "target_tilt_deg": math.degrees(goal[1].item())}
        self.head_target = measured.clone()
        raise TimeoutError(f"Head failed to settle, measured {torch.rad2deg(measured).tolist()} degrees, "
                           f"expected {torch.rad2deg(goal).tolist()}")

    def drive(self, dest, final=False):
        for _ in range(220):
            pos, yaw = self.base_pose()
            delta = dest - pos[:2]
            dist = float(np.linalg.norm(delta))
            if dist < (.011 if final else .095):
                return
            err = wrap(math.atan2(delta[1], delta[0]) - yaw)
            # Approach a nearby point in reverse when it lies behind the axle.
            direction = 1
            if abs(err) > math.pi / 2:
                direction = -1
                err = wrap(err + math.pi)
            speed = direction * float(np.clip(1.7 * dist, .115, .34)) * max(0., math.cos(err))
            if self.step_count % 50 == 0:
                wheels = self.robot.get_joint_velocities()[self.robot.base_control_idx].tolist()
                print("DRIVE", self.step_count, "xy", pos[:2].tolist(), "waypoint", dest.tolist(),
                      "yaw", yaw, "wheel_qvel", wheels, "twist", self.base_cmd, flush=True)
            yield self.command(speed if abs(err) < .7 else 0., float(np.clip(2.8*err, -1., 1.)))
        raise RuntimeError(f"Base failed to reach waypoint {dest.tolist()} from {self.base_pose()[0].tolist()}")

    def orient(self, target_yaw):
        for _ in range(120):
            err = wrap(target_yaw - self.base_pose()[1])
            if abs(err) < .012:
                return
            # Low wheel targets fall below the measured breakaway velocity.
            omega = math.copysign(float(np.clip(3.2 * abs(err), .46, .85)), err)
            if self.step_count % 30 == 0:
                print("ALIGN", self.step_count, "yaw_error", err, "command", omega, flush=True)
            yield self.command(0., omega)
        raise RuntimeError("Base yaw did not converge")

    def adjust_base(self, *, distance_m=0., angle_deg=0.):
        """Drive a short relative motion from the current base pose at 30 Hz."""
        start, initial_yaw = self.base_pose()
        start_xy = start[:2].copy()
        forward = np.array([math.cos(initial_yaw), math.sin(initial_yaw)])
        left = np.array([-forward[1], forward[0]])
        turning = angle_deg != 0.
        target_angle = math.radians(angle_deg)
        angle_tolerance = math.radians(.5 if turning else 1.5)
        prev_xy, prev_yaw = start_xy, initial_yaw
        stalled_turn_frames = 0
        settled = 0
        self.phase_at("rotate_base" if turning else "move_base")
        try:
            for _ in range(150):
                pos, yaw = self.base_pose()
                offset = pos[:2] - start_xy
                measured_distance = float(offset @ forward)
                measured_angle = wrap(yaw - initial_yaw)
                drift = float(np.linalg.norm(offset)) if turning else abs(float(offset @ left))
                if drift > (.03 if turning else .012):
                    yield self.command()
                    raise RuntimeError(f"Base drifted {drift:.3f} m off the requested motion")

                distance_error = distance_m - measured_distance
                yaw_error = wrap(target_angle - measured_angle)
                speed = angular = 0.
                # These lower command speeds overcome wheel stiction in the scene.
                if not turning and abs(distance_error) > .003:
                    speed = math.copysign(min(.15, max(.115, 2. * abs(distance_error))), distance_error)
                if abs(yaw_error) > angle_tolerance:
                    angular = math.copysign(min(.65, max(.46, 3.2 * abs(yaw_error))), yaw_error)

                yaw_step = abs(wrap(yaw - prev_yaw))
                if turning and angular and yaw_step < math.radians(.04):
                    stalled_turn_frames += 1
                    # After eight nearly stationary frames at 30 Hz, pulse the
                    # wheels at the turning speed also used by orient().
                    if stalled_turn_frames >= 8:
                        angular = math.copysign(.85, yaw_error)
                    if stalled_turn_frames == 10:
                        stalled_turn_frames = 0
                else:
                    stalled_turn_frames = 0

                stopped = np.linalg.norm(pos[:2] - prev_xy) < .0005 and yaw_step < math.radians(.1)
                if speed == 0. and angular == 0. and stopped:
                    settled += 1
                    if settled >= 5:
                        result = {"base_xy_yaw": [float(pos[0]), float(pos[1]), float(yaw)]}
                        if turning:
                            result["actual_angle_deg"] = math.degrees(measured_angle)
                        else:
                            result["actual_distance_m"] = measured_distance
                        return result
                else:
                    settled = 0
                prev_xy, prev_yaw = pos[:2].copy(), yaw
                yield self.command(speed, angular)
            yield self.command()
            raise TimeoutError("Base did not settle at the requested relative pose")
        finally:
            self.base_cmd = (0., 0.)

    def navigate(self, target):
        obj = self.resolve(navigation_station(target, self.stations))
        self.phase_at("plan_path")
        pos, yaw = self.base_pose()
        object_xy = xyz(obj.aabb_center)[:2]
        # Offset is world-frame. Correct for the wrist along the desired heading.
        forward = np.array([math.cos(yaw), math.sin(yaw)])
        wrist_x = float((self.pinch()[:2] - pos[:2]) @ forward)
        approach = self.approaches.get(obj.name, {})
        target_yaw = math.radians(approach.get("yaw_deg", 0.))
        direction = np.array([math.cos(target_yaw), math.sin(target_yaw)])
        dest = object_xy + np.array(approach.get("offset_xy", [0., .62])) - wrist_x * direction
        self.nav_goal = dest.tolist()
        start = torch.tensor(pos[:2], dtype=torch.float32)
        end = torch.tensor(dest, dtype=torch.float32)
        path, distance = self.env.scene.trav_map.get_shortest_path(0, start, end, entire_path=True)
        if path is None:
            raise RuntimeError(f"No traversable path to {dest.tolist()}")
        points = xyz(path)
        self.phase_at("track_waypoints")
        for p in points[1:]:
            if np.linalg.norm(p - dest) > .20:
                yield from self.drive(p)
        yield from self.drive(dest, final=True)
        self.phase_at("align")
        yield from self.orient(target_yaw)
        yield from self.wait(6)
        return {"goal_xy_m": self.nav_goal, "goal_yaw_rad": target_yaw,
                "planned_waypoints": len(points), "geodesic_m": float(distance)}

    def move_tip(self, point, target, *, tolerance=.009, steps=140):
        # JointController drives the lift and four prismatic extension stages.
        # Feedback uses the hand or a grasped object's center in world coordinates.
        target = np.asarray(target, dtype=float)
        for _ in range(steps):
            pos = np.asarray(point())
            _, yaw = self.base_pose()
            right = np.array([math.sin(yaw), -math.cos(yaw)])
            radial = float((target[:2] - pos[:2]) @ right)
            dz = float(target[2] - pos[2])
            if max(abs(radial), abs(dz)) < tolerance:
                return
            joints = self.robot.get_joint_positions()[self.arm_idx]
            self.q[0] = float(np.clip(float(joints[0]) + np.clip(dz, -.042, .042), .015, 1.07))
            total = float(joints[1:5].sum()) + float(np.clip(radial, -.045, .045))
            self.q[1:5] = float(np.clip(total/4, 0., .126))
            yield self.command()
        raise RuntimeError(f"Telescopic target out of reach or obstructed: target={target.tolist()} measured={point().tolist()} joints={self.q.tolist()}")

    def _withdraw_empty_gripper(self):
        self.phase_at("clear_after_missed_pick")
        point = self.pinch().copy()
        lift = float(self.robot.get_joint_positions()[self.arm_idx][0])
        point[2] += min(.08, max(0., 1.07 - lift))
        yield from self.move_tip(self.pinch, point, steps=55)

        self.phase_at("retract_after_missed_pick")
        for _ in range(90):
            if self.robot.is_grasping(self.arm) != IsGraspingState.FALSE:
                raise RuntimeError("Gripper no longer confirmed empty")
            stages = self.robot.get_joint_positions()[self.arm_idx][1:5]
            if float(stages.abs().max()) <= .002:
                self.q[1:5] = 0.
                break
            self.q[1:5] = (stages - .006).clamp_min(0.)
            yield self.command()
        else:
            raise RuntimeError("Telescoping joints did not reach the retracted position")

        self.phase_at("open_after_missed_pick")
        yield from self.release(phase=False)

    def pick(self, name):
        obj = self.resolve(name)
        if self.holding():
            raise RuntimeError("Gripper occupied")
        self.phase_at("open_and_align_lift")
        self.grip = 1.
        yield from self.wait(7)
        target = xyz(obj.aabb_center).copy()
        bottom, top = obj.aabb
        target[2] = grasp_height(float(bottom[2]), float(top[2]))
        pinch = self.pinch()
        yield from self.move_tip(self.pinch, [*pinch[:2], target[2]])
        self.phase_at(f"extend_to_{name}")
        yield from self.move_tip(self.pinch, target)
        yield from self.wait(4)
        self.phase_at("close_fingers")
        self.grip = -1.
        for _ in range(55):
            yield self.command()
            if self.holding(obj):
                break
        if not self.holding(obj):
            fingers = [xyz(x.get_position_orientation()[0]).tolist() for x in self.robot.finger_links[self.arm]]
            miss = f"No grasp on {name}: pinch={self.pinch().tolist()} object={xyz(obj.aabb_center).tolist()} finger_pivots={fingers}"
            if self.robot.is_grasping(self.arm) != IsGraspingState.FALSE:
                raise RuntimeError(f"{miss}; gripper not confirmed empty, keeping its grasp")
            try:
                yield from self._withdraw_empty_gripper()
            except RuntimeError as exc:
                # Idle ticks reuse q. Hold the measured pose if withdrawal is obstructed.
                self.q = self.robot.get_joint_positions()[self.arm_idx].clone()
                raise RuntimeError(f"{miss}; empty-gripper withdrawal failed: {exc}") from exc
            raise RuntimeError(f"{miss}; empty gripper retracted and opened")
        self.phase_at("lift")
        target = self.pinch().copy()
        target[2] += .19
        yield from self.move_tip(self.pinch, target)
        self.phase_at("retract_for_transport")
        self.q[1:5] = .015
        yield from self.wait(28)
        if not self.holding(obj):
            raise RuntimeError(f"Grasp lost while lifting {name}")
        return {"controller_result": "lift_and_retract_completed"}

    def place(self, name, destination, inside):
        obj = self.resolve(name)
        dest = self.resolve(destination)
        if not self.holding(obj):
            raise RuntimeError(f"The requested object {name} is not held")
        if inside and not any(link.is_meta_link and link.meta_link_type in ("fillable", "openfillable")
                              for link in dest.links.values()):
            raise ValueError(f"{destination} has no annotated container volume")
        def center():
            return xyz(obj.aabb_center)
        xy = xyz(dest.aabb_center)[:2]
        if not inside:
            _, yaw = self.base_pose()
            obstacles = [[xyz(v) for v in other.aabb] for prop in self.obstacles
                         if (other := self.objects[prop]) is not obj and other is not dest]
            xy = table_drop_point([xyz(v) for v in dest.aabb], xyz(obj.aabb_extent), center()[:2],
                                  (math.sin(yaw), -math.cos(yaw)), obstacles)
        halfheight = float(obj.aabb_extent[2]) / 2
        top = float(dest.aabb[1][2])
        point = center().copy()
        point[2] = max(top + halfheight + .12, point[2])
        self.phase_at("clear_rim")
        yield from self.move_tip(center, point)
        self.phase_at("extend_over_target")
        yield from self.move_tip(center, [*xy, point[2]])
        self.phase_at("lower")
        yield from self.move_tip(center, [*xy, top + halfheight + (.035 if inside else .023)])
        self.phase_at("release")
        yield from self.release(phase=False)
        self.phase_at("withdraw")
        target = self.pinch().copy()
        target[2] += .12
        yield from self.move_tip(self.pinch, target)
        self.q[1:5] = 0.
        yield from self.wait(18)
        self.phase_at("settle")
        yield from self.wait(40)
        return {"controller_result": "release_and_retreat_completed"}

    def release(self, phase=True):
        if phase:
            self.phase_at("release")
        self.grip = 1.
        yield from self.wait(22)
        if self.holding():
            raise RuntimeError("Gripper retained an object after opening")
        return {"controller_result": "open_completed"}

    def actions(self, skill, target=None, object_id=None):
        self.nav_goal = None
        if skill == "look":
            return (yield from self.look(target))
        if skill == "look_at_gripper":
            return (yield from self.look(GRIPPER_VIEW_DEG))
        if skill in ("move_base", "rotate_base"):
            return (yield from self.adjust_base(**target))
        if skill == "navigate":
            return (yield from self.navigate(target))
        if skill == "pick":
            return (yield from self.pick(object_id or target))
        if skill in ("place_in", "place_on"):
            return (yield from self.place(object_id, target, skill == "place_in"))
        if skill == "release":
            return (yield from self.release())
        raise ValueError(f"Unknown skill {skill!r}")
