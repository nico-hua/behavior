"""Dual-arm, top-down packing beside a row of stations; yield actions to the fleet clock."""
from copy import deepcopy
import math

import numpy as np
import torch
from scipy.spatial.transform import Rotation

from omnigibson.controllers.controller_base import IsGraspingState
from omnigibson.object_states import OnTop, Touching

from .motion import R1Arm, carton_grasp_yaw, inside_box, tilt_deg


ARMS = ("left", "right")
# Source, operating arm, packing X in metres relative to the tote centre.
ORDER = {
    "water_bottle": ("water_pad", "left", -.143),
    "cookie_box": ("food_pad", "right", 0.),
    "can": ("drink_pad", "left", .143),
}
TOTE = "blue_tote"
SHIP = "shipping_table"
DOWN = Rotation.from_euler("z", -math.pi / 2).as_matrix() @ np.diag([1., -1., -1.])


def vec(x):
    return x.detach().cpu().numpy().astype(float, copy=True)


def pose(body):
    pos, quat = body.get_position_orientation()
    return vec(pos), vec(quat)


def supported(item, surface):
    for state in (Touching, OnTop):
        item.states[state].clear_cache()
    return bool(item.states[OnTop].get_value(surface))


class R1Adapter:
    max_skill_steps = 1100

    def __init__(self, env, robot, scene):
        self.robot = robot
        self.robot_id = robot.name
        self.scene = scene
        self.objects = {k: env.scene.object_registry("name", k) for k in scene.objects}
        self.box = self.objects[TOTE]
        self.freq = scene.layout["environment"]["action_frequency"]
        self.ik = {a: R1Arm(robot.urdf_path, a) for a in ARMS}
        self.ctrl = robot.controller_action_idx
        self.q = self.measured()
        self.trunk = vec(robot.get_joint_positions()[robot.trunk_control_idx])
        self.grip = {a: 1. for a in ARMS}
        self.velocity = np.zeros(3)
        self.stage = "empty_hands"
        self.step_count = 0
        self.current_skill = self.current_skill_id = self.phase = None

    def measured(self):
        joints = self.robot.get_joint_positions()
        return {a: vec(joints[self.robot.arm_control_idx[a]]) for a in ARMS}

    def base_pose(self):
        xyz, quat = pose(self.robot)
        return xyz, float(Rotation.from_quat(quat).as_euler("xyz")[2])

    def base_velocity_xy(self, yaw):
        return Rotation.from_euler("z", yaw).apply([*self.velocity[:2], 0])[:2]

    def hand_holds(self, arm, obj=None):
        return self.robot.is_grasping(arm, candidate_obj=obj) == IsGraspingState.TRUE

    def holding(self, obj=None):
        return any(self.hand_holds(a, obj) for a in ARMS)

    def contains(self, obj, container):
        if container is not self.box:
            return None
        return obj.name in ORDER and inside_box(vec(obj.aabb_center), vec(obj.aabb_extent) / 2, *pose(self.box))

    def packed(self):
        return [k for k in ORDER if self.contains(self.objects[k], self.box)]

    def status(self):
        hands = {a: next((k for k in (*ORDER, TOTE) if self.hand_holds(a, self.objects[k])), None)
                 for a in ARMS}
        return {**hands, "stage": self.stage, "packed": self.packed(),
                "holding_both": all(name == TOTE for name in hands.values())}

    def command(self):
        cmd = torch.zeros(self.robot.action_dim, dtype=torch.float32)
        cmd[self.ctrl["base"]] = torch.as_tensor(self.velocity, dtype=torch.float32)
        cmd[self.ctrl["trunk"]] = torch.as_tensor(self.trunk, dtype=torch.float32)
        for arm in ARMS:
            cmd[self.ctrl["arm_" + arm]] = torch.as_tensor(self.q[arm], dtype=torch.float32)
            cmd[self.ctrl["gripper_" + arm]] = self.grip[arm]
        return cmd

    def hold_command(self):
        self.velocity.fill(0.)
        self.q = self.measured()
        return self.command()

    def capture_controls(self):
        return deepcopy((self.q, self.trunk, self.grip, self.stage))

    def restore_controls(self, state):
        self.q, self.trunk, self.grip, self.stage = deepcopy(state)
        self.velocity.fill(0.)

    def controls_idle(self):
        return self.stage == "empty_hands" and all(v > 0 for v in self.grip.values()) and not self.velocity.any()

    def tip(self, arm):
        return vec(self.robot.eef_links[arm].get_position_orientation()[0])

    def after_step(self):
        self.step_count += 1
        return {"step": self.step_count, "phase": self.phase,
                "arm_joint_positions": {k: q.tolist() for k, q in self.measured().items()},
                "gripper_command": self.grip.copy(), "base_command": self.velocity.tolist(),
                "wrist_positions_m": {k: self.tip(k).tolist() for k in ARMS},
                "tote_position_m": pose(self.box)[0].tolist(), **self.status()}

    def guard(self, load):
        if load is None:
            return
        if load == TOTE:
            if not all(self.hand_holds(a, self.box) for a in ARMS):
                raise RuntimeError("Lost a tote grip; motion stopped")
            if self.packed() != list(ORDER) or tilt_deg(pose(self.box)[1]) > 8:
                raise RuntimeError("Tote tilted or lost cargo; motion stopped")
            span = self.tip("left") - self.tip("right")
            if np.linalg.norm(span - [.548, 0., 0.]) > .022:
                raise RuntimeError("Wrist separation or height exceeded tolerance")
        elif not self.hand_holds(ORDER[load][1], self.objects[load]):
            raise RuntimeError(f"Lost grip on {load}")

    def wait(self, ticks, load=None):
        for _ in range(ticks):
            self.guard(load)
            yield self.command()

    def drive(self, xy, load=None):
        """World XY feedback, forward/lateral velocity commands in the base frame."""
        target = np.asarray(xy)
        if not (-1.85 <= target[0] <= 1.65 and -.060 <= target[1] <= .35):
            raise ValueError("Requested base position is outside the packing lane")
        self.phase = "transport" if load else "align_station"
        vmax = .135 if load == TOTE else .32
        accel = (.25 if load == TOTE else .55) / self.freq
        try:
            for _ in range(18 * self.freq):
                self.guard(load)
                pos, yaw = self.base_pose()
                delta = target - pos[:2]
                dyaw = math.remainder(-math.pi / 2 - yaw, math.tau)
                if np.linalg.norm(delta) < .004 and abs(dyaw) < .005 and np.linalg.norm(self.velocity) < .03:
                    break
                local = Rotation.from_euler("z", -yaw).apply([*delta, 0])[:2]
                # Ramp velocity down before reaching the goal.
                speed = np.minimum(vmax, np.sqrt(1.3 * accel * self.freq * np.abs(local)))
                desired = np.clip(2.8 * local, -speed, speed)
                self.velocity[:2] += np.clip(desired - self.velocity[:2], -accel, accel)
                self.velocity[2] = np.clip(2. * dyaw, -.2, .2)
                yield self.command()
            else:
                raise RuntimeError(f"R1 could not reach {target.tolist()}")
        finally:
            self.velocity.fill(0.)
        yield from self.wait(8, load)
        if np.linalg.norm(self.base_pose()[0][:2] - target) > .012:
            raise RuntimeError("R1 station drift after braking")

    def move(self, goals, phase, load=None, speed=.135, yaw=0.):
        """Interpolate both arm targets on one timeline and check the observed endpoints."""
        self.phase = phase
        origin, quat = pose(self.robot.links["torso_link4"])
        inv = Rotation.from_quat(quat).inv()
        orientation = inv.as_matrix() @ Rotation.from_euler("z", yaw).as_matrix() @ DOWN
        starts = {a: self.tip(a) for a in goals}
        distance = max(np.linalg.norm(goals[a] - xyz) for a, xyz in starts.items())
        parts = max(1, math.ceil(distance / .014))
        for fraction in np.linspace(0., 1., parts + 1)[1:]:
            targets = {}
            for a, start in starts.items():
                local = inv.apply(start + fraction * (goals[a] - start) - origin)
                targets[a] = self.ik[a].solve(self.q[a], local, orientation)
            initial = self.q.copy()
            duration = max(distance / (speed * parts),
                           max(np.max(abs(q - initial[a])) for a, q in targets.items()) / 1.1)
            for t in np.linspace(0., 1., max(1, math.ceil(duration * self.freq)) + 1)[1:]:
                self.guard(load)
                for a, goal in targets.items():
                    self.q[a] = initial[a] + t * (goal - initial[a])
                yield self.command()
                if any(np.max(abs(self.q[a] - q)) > .20 for a, q in self.measured().items()):
                    raise RuntimeError(f"Blocked arm during {phase}")
        yield from self.wait(8, load)
        if any(np.linalg.norm(self.tip(a) - xyz) > .011 for a, xyz in goals.items()):
            raise RuntimeError(f"Wrist target missed during {phase}")

    def turn_wrist(self, arm, yaw, load=None):
        # Joint 6 rotates about the downward tool axis through the pinch point.
        # Only rotate at hover height so the fingers clear the carton and pad.
        self.phase = "align_grip" if load is None else "square_carton"
        start = self.q[arm][-1]
        end = start - yaw
        if not self.ik[arm].lower[-1] + .01 < end < self.ik[arm].upper[-1] - .01:
            raise ValueError("Wrist rotation exceeds joint limit")
        for angle in np.linspace(start, end, math.ceil(abs(yaw) * self.freq) + 1)[1:]:
            self.guard(load)
            self.q[arm][-1] = angle
            yield self.command()
        yield from self.wait(6, load)
        if abs(self.measured()[arm][-1] - end) > .035:
            raise RuntimeError("Wrist rotation blocked")

    def clamp(self, arms, name):
        self.phase = "close_grippers"
        for a in arms:
            self.grip[a] = -1.
        for _ in range(26):
            yield self.command()
            if all(self.hand_holds(a, self.objects[name]) for a in arms):
                self.guard(name)
                return
        # Do not lift if only one gripper contacted the box.
        yield from self.release(arms)
        raise RuntimeError(f"Required contacts not established on {name}")

    def release(self, arms):
        self.phase = "release"
        for a in arms:
            self.grip[a] = 1.
        yield from self.wait(16)
        if any(self.hand_holds(a) for a in arms):
            raise RuntimeError("Grip was not released")

    def pick(self, name):
        if self.holding() or name not in ORDER or self.stage != "empty_hands":
            raise ValueError("Pick requires empty hands and a packing item")
        expected = list(ORDER)[:list(ORDER).index(name)]
        if self.packed() != expected:
            raise ValueError("Check packing order and existing contents")
        source, arm, _ = ORDER[name]
        obj = self.objects[name]
        if not supported(obj, self.objects[source]):
            raise ValueError(f"{name} is not ready at {source}")
        yaw = 0.
        if name == "cookie_box":
            yaw = carton_grasp_yaw(pose(obj)[1], self.scene.objects[name]["simulation"]["bounding_box"])
        elif float(obj.aabb_extent[0]) > .089:
            raise ValueError(f"{name} exceeds the gripper aperture")
        lateral = .25 if arm == "left" else -.25
        yield from self.drive(vec(obj.aabb_center)[:2] - [lateral, -.585])
        tip = vec(obj.aabb_center)
        tip[2] = float(obj.aabb[1][2]) - .030
        hover = np.r_[tip[:2], .869]
        yield from self.move({arm: hover}, "above_item")
        if yaw:
            yield from self.turn_wrist(arm, yaw)
        yield from self.move({arm: tip}, "descend_to_item", yaw=yaw)
        yield from self.clamp([arm], name)
        yield from self.move({arm: hover}, "raise_item", name, yaw=yaw)
        if yaw:
            yield from self.turn_wrist(arm, -yaw, name)

    def pack(self, name, target):
        if target != TOTE or name not in ORDER:
            raise ValueError("Place an order item in the blue tote")
        _, arm, slot = ORDER[name]
        self.guard(name)
        lateral = .25 if arm == "left" else -.25
        origin, quat = pose(self.box)
        goal = origin + Rotation.from_quat(quat).apply([slot, 0, 0])
        yield from self.drive(goal[:2] - [lateral, -.585], name)
        obj = self.objects[name]
        drop = self.tip(arm) + goal - vec(obj.aabb_center)
        # Tote floor Z is -68 mm from its origin. Release 7 mm above it.
        drop[2] += .5 * float(obj.aabb_extent[2]) - .061
        hover = np.r_[drop[:2], .869]
        yield from self.move({arm: hover}, "above_slot", name)
        yield from self.move({arm: drop}, "lower_item", name, .10)
        yield from self.release([arm])
        yield from self.move({arm: hover}, "clear_slot")
        if not self.contains(obj, self.box) or np.linalg.norm(vec(obj.get_linear_velocity())) > .025:
            raise RuntimeError(f"{name} did not settle in the tote")

    def grasp_tote(self, name):
        if name != TOTE or self.stage != "empty_hands" or self.holding():
            raise ValueError("Both hands must be empty before gripping the tote")
        if self.packed() != list(ORDER) or not supported(self.box, self.objects["packing_table"]):
            raise RuntimeError("Incomplete order or tote not on packing table")
        origin, quat = pose(self.box)
        if abs(Rotation.from_quat(quat).as_euler("xyz")[2]) > .05:
            raise RuntimeError("Tote yaw outside calibrated grasp window")
        yield from self.drive(origin[:2] + [0., .585])
        goals = self.rim_targets()
        yield from self.move({a: np.r_[p[:2], .869] for a, p in goals.items()}, "above_rims")
        yield from self.move(goals, "straddle_rims")
        yield from self.clamp(ARMS, TOTE)
        self.stage = "grasped"

    def rim_targets(self):
        pos, quat = pose(self.box)
        rot = Rotation.from_quat(quat)
        return {a: pos + rot.apply([x, 0., .047]) for a, x in zip(ARMS, (.274, -.274))}

    def raise_tote(self):
        if self.stage != "grasped":
            raise ValueError("Grasp before lifting")
        self.guard(TOTE)
        start = pose(self.box)[0][2]
        yield from self.move({a: self.tip(a) + [0., 0., .090] for a in ARMS}, "raise_tote", TOTE, .08)
        if pose(self.box)[0][2] < start + .074:
            raise RuntimeError("Tote did not lift clear of the table")
        self.stage = "lifted"

    def transport(self, target):
        if target != SHIP or self.stage != "lifted":
            raise ValueError("Transport requires a lifted tote and shipping table")
        self.guard(TOTE)
        offset = vec(self.objects[target].aabb_center)[:2] - pose(self.box)[0][:2]
        yield from self.drive(self.base_pose()[0][:2] + offset, TOTE)
        self.stage = "at_destination"

    def lower_tote(self, name, target):
        if name != TOTE or target != SHIP or self.stage != "at_destination":
            raise ValueError("Move the loaded tote over the shipping table before lowering")
        self.guard(TOTE)
        surface = self.objects[target]
        dz = float(surface.aabb[1][2]) + .006 - float(self.box.aabb[0][2])
        yield from self.move({a: self.tip(a) + [0., 0., dz] for a in ARMS}, "lower_tote", TOTE, .07)
        yield from self.release(ARMS)
        yield from self.move({a: np.r_[self.tip(a)[:2], .869] for a in ARMS}, "clear_tote")
        if self.packed() != list(ORDER) or not supported(self.box, surface):
            raise RuntimeError("Tote or cargo misplaced at shipping table")
        self.stage = "empty_hands"

    def execute_skill(self, skill, arguments):
        if skill == "pick":
            yield from self.pick(arguments["target"])
        elif skill == "place_in":
            yield from self.pack(arguments["object"], arguments["target"])
        elif skill == "grasp_container_bimanual":
            yield from self.grasp_tote(arguments["target"])
        elif skill == "lift_container":
            yield from self.raise_tote()
        elif skill == "carry_container":
            yield from self.transport(arguments["target"])
        elif skill == "place_container":
            yield from self.lower_tote(arguments["object"], arguments["target"])
            return {**self.status(), "placed_on": arguments["target"]}
        elif skill == "move_base_xy":
            if self.holding():
                raise RuntimeError("Manual base correction requires empty hands")
            yield from self.drive(self.base_pose()[0][:2] + [arguments["dx"], arguments["dy"]])
        elif skill == "get_gripper_state":
            yield self.command()
        else:
            raise ValueError(f"Unsupported R1 skill: {skill}")
        return self.status()
