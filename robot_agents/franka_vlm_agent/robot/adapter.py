"""Panda workcell. Yield one action at a time to the shared simulator clock."""
import math

import numpy as np
import torch
from scipy.spatial.transform import Rotation

from omnigibson.controllers.controller_base import IsGraspingState
from omnigibson.object_states import OnTop, Touching

from .motion import PandaIK


def array(tensor):
    return tensor.detach().cpu().numpy().astype(float, copy=True)


class FrankaAdapter:
    max_skill_steps = 1200

    def __init__(self, env, robot, scene):
        self.robot, self.robot_id = robot, robot.name
        self.arm = robot.default_arm
        self.arm_idx = robot.arm_control_idx[self.arm]
        self.finger_idx = robot.gripper_control_idx[self.arm]
        self.ctrl = robot.controller_action_idx
        self.objects = {k: env.scene.object_registry("name", k) for k in scene.objects}
        self.candidates = scene.by_role("graspable")
        workspace = scene.robots[robot.name].get("workspace", {})
        self.surfaces = workspace.get("reachable_surfaces", scene.by_role("surface"))
        self.ik = PandaIK(robot.urdf_path)
        self.q = self.measured_q()
        self.home = self.q.copy()
        self.grip = 1.
        self.step_count = 0
        self.phase = self.current_skill = self.current_skill_id = None
        self.freq = scene.layout["environment"]["action_frequency"]
        origin, quat = robot.get_position_orientation()
        self.origin = array(origin)
        self.rotation = Rotation.from_quat(array(quat))
        self.eef = robot.links["eef_link"]
        print("PANDA ready", self.robot_id, self.origin, self.q, "ee", self.tip(), flush=True)

    def measured_q(self):
        return array(self.robot.get_joint_positions()[self.arm_idx])

    def resolve(self, name):
        if name not in self.objects:
            raise ValueError(f"Unknown workcell object {name!r}")
        return self.objects[name]

    def holding(self, obj=None):
        return self.robot.is_grasping(self.arm, candidate_obj=obj) == IsGraspingState.TRUE

    def base_pose(self):
        return self.origin, float(self.rotation.as_euler("xyz")[2])

    def local(self, position):
        return self.rotation.inv().apply(position - self.origin)

    def tip(self):
        return self.local(array(self.eef.get_position_orientation()[0]))

    def is_retracted(self):
        return bool(np.max(abs(self.measured_q() - self.home)) < .055 and not self.holding())

    def status(self):
        held = next((name for name in self.candidates if self.holding(self.objects[name])), None)
        return {"held_object": held, "gripper_open": self.grip > 0 and held is None,
                "retracted": self.is_retracted(), "ee_position_m": array(self.eef.get_position_orientation()[0]).tolist()}

    def command(self):
        action = torch.zeros(self.robot.action_dim, dtype=torch.float32)
        action[self.ctrl["arm_" + self.arm]] = torch.as_tensor(self.q, dtype=torch.float32)
        action[self.ctrl["gripper_" + self.arm]] = self.grip
        return action

    def hold_command(self):
        self.q = self.measured_q()
        return self.command()

    def capture_controls(self):
        return {"q": self.q.copy(), "grip": self.grip}

    def restore_controls(self, state):
        self.q = state["q"].copy()
        self.grip = state["grip"]

    def controls_idle(self):
        return self.grip > 0

    def after_step(self):
        self.step_count += 1
        pos, quat = self.eef.get_position_orientation()
        return {"step": self.step_count, "phase": self.phase,
                "arm_joint_positions": self.measured_q().tolist(), "arm_target_rad": self.q.tolist(),
                "gripper_joint_positions": array(self.robot.get_joint_positions()[self.finger_idx]).tolist(),
                "gripper_command": self.grip, "ee_position_m": array(pos).tolist(),
                "ee_orientation_xyzw": array(quat).tolist(), "holding": self.holding()}

    def wait(self, count):
        for _ in range(count):
            yield self.command()

    def move(self, point, phase, *, carrying=None, speed=.22):
        self.phase = phase
        goal = np.asarray(point, dtype=float)
        print("PANDA", phase, goal.round(4), flush=True)
        for q in self.ik.segment(self.q, goal):
            start = self.q
            distance = np.linalg.norm(self.ik.fk(q)[:3, 3] - self.ik.fk(start)[:3, 3])
            ticks = max(1, math.ceil(self.freq * max(distance / speed, max(abs(q - start)) / 1.30)))
            for fraction in np.linspace(0, 1, ticks + 1)[1:]:
                self.q = start + fraction * (q - start)
                yield self.command()
                if carrying is not None and not self.holding(carrying):
                    raise RuntimeError(f"Lost {carrying.name} during {phase}")
                if max(abs(self.measured_q() - self.q)) > .22:
                    raise RuntimeError(f"Panda obstructed during {phase}, tip={self.tip().tolist()}")
        for _ in range(22):
            yield self.command()
            if carrying is not None and not self.holding(carrying):
                raise RuntimeError(f"Lost {carrying.name} settling at {phase}")
            if np.linalg.norm(self.tip() - goal) < .003:
                break
        if np.linalg.norm(self.tip() - goal) > .009:
            raise RuntimeError(f"Missed {phase}: measured={self.tip().tolist()}, goal={goal.tolist()}")

    def surface(self, name):
        if name not in self.surfaces:
            raise ValueError(f"Outside fixed arm workspace: {name}")
        dest = self.resolve(name)
        point = array(dest.aabb_center)
        point[2] = float(dest.aabb[1][2])
        return self.local(point)

    def transit(self, point, carrying=None):
        # An open side lane connects the workcell's two adjoining surfaces.
        start = self.ik.fk(self.q)[:3, 3].copy()
        x = min(start[0], point[0], .34)
        if start[0] > x + .002:
            yield from self.move([x, start[1], start[2]], "back_out", carrying=carrying)
        height = max(start[2], point[2])
        if height > start[2] + .002:
            yield from self.move([x, start[1], height], "clear_surface", carrying=carrying)
        if abs(start[1] - point[1]) > .002:
            yield from self.move([x, point[1], height], "cross_to_station", carrying=carrying)
        yield from self.move(point, "approach_station", carrying=carrying)

    def pick(self, name):
        obj = self.resolve(name)
        if self.holding():
            raise RuntimeError("Gripper occupied")
        if not any(obj.states[OnTop].get_value(self.resolve(k)) for k in self.surfaces):
            raise RuntimeError(f"{name} is not on a reachable work surface")
        target = self.local(array(obj.aabb_center))
        target[2] -= .007
        if float(obj.aabb_extent[1]) > .079:
            raise RuntimeError("Object exceeds the available Panda hand opening")
        self.grip = 1.
        yield from self.wait(5)
        approach = target - [.12, 0., 0.]
        if np.linalg.norm(self.tip() - approach) > .015:
            yield from self.transit(approach)
        # The finger pads extend only a few millimetres beyond eef_link.
        target[0] -= .011
        yield from self.move(target, "approach_object", speed=.095)
        yield from self.wait(5)
        self.phase = "grasp"
        self.grip = -1.
        for _ in range(30):
            yield self.command()
            if self.holding(obj):
                break
        if not self.holding(obj):
            if self.robot.is_grasping(self.arm) != IsGraspingState.FALSE:
                raise RuntimeError(f"Could not confirm grasp of {name}, preserving current grip")
            self.grip = 1.
            yield from self.wait(8)
            raise RuntimeError(f"Missed {name}: tip={self.tip()}, center={self.local(array(obj.aabb_center))}")
        yield from self.wait(4)
        target[2] += .052
        yield from self.move(target, "lift", carrying=obj, speed=.11)
        target[0] -= .155
        yield from self.move(target, "leave_shelf", carrying=obj)
        if not self.holding(obj):
            raise RuntimeError(f"Lost {name} leaving source")
        return {**self.status(), "controller_result": "grasp_confirmed"}

    def place(self, name, destination):
        obj = self.resolve(name)
        if not self.holding(obj):
            raise RuntimeError(f"Not holding {name}")
        center = self.surface(destination)
        offset = self.local(array(obj.aabb_center)) - self.tip()
        drop = center - offset
        drop[2] += .5 * float(obj.aabb_extent[2]) + .007
        hover = drop + [0., 0., .13]
        yield from self.transit(hover - [.15, 0., 0.], carrying=obj)
        yield from self.move(hover, "above_destination", carrying=obj)
        # Measure the real grasp transform again after transport.
        correction = center - self.local(array(obj.aabb_center))
        correction[2] += float(obj.aabb_extent[2]) / 2 + .006
        drop = self.tip() + correction
        yield from self.move(drop, "lower", carrying=obj, speed=.09)
        yield from self.release()
        yield from self.move(drop - [.16, 0., 0.], "withdraw", speed=.12)
        yield from self.wait(15)
        for state in (Touching, OnTop):
            obj.states[state].clear_cache()
        if not obj.states[OnTop].get_value(self.resolve(destination)):
            raise RuntimeError(f"{name} not supported by {destination} after release")
        yield from self.retract()
        return {**self.status(), "placed_on": destination, "controller_result": "placed_and_retracted"}

    def release(self):
        self.phase = "release"
        self.grip = 1.
        yield from self.wait(20)
        if self.holding():
            raise RuntimeError("Still holding after release")
        return self.status()

    def retract(self):
        if self.holding():
            raise RuntimeError("Place held object before parking")
        if not self.is_retracted():
            yield from self.transit(self.ik.fk(self.home)[:3, 3])
            self.phase = "park"
            start = self.q
            n = max(1, math.ceil(max(abs(start - self.home)) * self.freq))
            for t in np.linspace(0., 1., n + 1)[1:]:
                self.q = start + t * (self.home - start)
                yield self.command()
        yield from self.wait(8)
        if not self.is_retracted():
            raise RuntimeError("Arm did not reach its parked configuration")
        return self.status()

    def execute_skill(self, skill, arguments):
        if skill == "pick":
            return (yield from self.pick(arguments["target"]))
        if skill == "place_on":
            return (yield from self.place(arguments["object"], arguments["target"]))
        if skill == "release":
            return (yield from self.release())
        if skill == "retract":
            return (yield from self.retract())
        if skill == "look_at":
            if self.holding():
                raise RuntimeError("Do not move to an observation pose while carrying")
            view = self.surface(arguments["target"]) + [-.16, 0., .09]
            yield from self.transit(view)
            yield from self.wait(5)
            return self.status()
        if skill == "get_gripper_state":
            return self.status()
        raise ValueError(f"Unknown Panda skill: {skill}")
