"""Fetch workcell controller. All motions advance on the shared simulator clock."""
import math

import numpy as np
from scipy.spatial.transform import Rotation
import torch

from omnigibson.controllers.controller_base import IsGraspingState
from omnigibson.object_states import OnTop, Touching

from .motion import LIFT, door_state, forward, segment


def array(value):
    return value.detach().cpu().numpy().astype(float, copy=True)


class FetchAdapter:
    max_skill_steps = 1100

    def __init__(self, env, robot, scene):
        self.robot, self.robot_id = robot, robot.name
        self.scene = scene
        self.bodies = {key: env.scene.object_registry("name", key) for key in scene.objects}
        workspace = scene.robots[self.robot_id]["workspace"]
        self.surfaces = workspace["reachable_surfaces"]
        self.cabinet_surface = workspace["bindings"]["cabinet_surface"]
        self.arm = robot.default_arm
        self.ctrl = robot.controller_action_idx
        self.eef = robot.links[robot.eef_link_names[self.arm]]
        self.cabinet = self.bodies[workspace["bindings"]["cabinet"]]
        self.panel = self.cabinet.links["panel"]
        self.freq = scene.layout["environment"]["action_frequency"]
        self.q, self.grip, self.speed = self.joints(), 1., 0.
        self.step_count = 0
        self.phase = self.current_skill = self.current_skill_id = None

    def joints(self):
        return array(self.robot.get_joint_positions()[self.robot.arm_control_idx[self.arm]])

    def holding(self, obj=None):
        return self.robot.is_grasping(self.arm, candidate_obj=obj) == IsGraspingState.TRUE

    def base_pose(self):
        pos, quat = self.robot.get_position_orientation()
        return array(pos), float(Rotation.from_quat(array(quat)).as_euler("xyz")[2])

    def base_velocity_xy(self, yaw):
        return self.speed * math.cos(yaw), self.speed * math.sin(yaw)

    def local(self, xyz):
        pos, quat = self.robot.get_position_orientation()
        return Rotation.from_quat(array(quat)).inv().apply(xyz - array(pos))

    def tip(self):
        return array(self.eef.get_position_orientation()[0])

    def public_state(self):
        return door_state(self.cabinet.get_joint_positions()[0])

    def status(self):
        held = next((obj.name for obj in self.bodies.values() if self.holding(obj)), None)
        return {**self.public_state(), "held_object": held}

    def command(self, turn=0.):
        action = torch.zeros(self.robot.action_dim, dtype=torch.float32)
        action[self.ctrl["base"]] = torch.tensor([self.speed, turn])
        action[self.ctrl["camera"]] = torch.tensor([-.25, .68])
        action[self.ctrl["trunk"]] = LIFT
        action[self.ctrl["arm_" + self.arm]] = torch.tensor(self.q, dtype=torch.float32)
        action[self.ctrl["gripper_" + self.arm]] = self.grip
        return action

    def hold_command(self):
        self.speed, self.q = 0., self.joints()
        return self.command()

    def capture_controls(self):
        return {"q": self.q.copy(), "grip": self.grip}

    def restore_controls(self, state):
        self.q, self.grip, self.speed = state["q"].copy(), state["grip"], 0.

    def controls_idle(self):
        return self.speed == 0. and self.grip > 0.

    def after_step(self):
        self.step_count += 1
        return {"step": self.step_count, "phase": self.phase, "arm_joint_positions": self.joints().tolist(),
                "ee_position_m": self.tip().tolist(), "gripper_command": self.grip,
                "base_speed_m_s": self.speed, **self.status()}

    def wait(self, ticks):
        for _ in range(ticks):
            yield self.command()

    def navigate(self, target):
        # All three work surfaces use the same station, facing world -Y.
        if target not in self.surfaces or self.holding():
            raise ValueError("Empty hand and a reachable Fetch station required")
        spec = self.scene.objects[target]["approach"]
        station = array(self.bodies[target].get_position_orientation()[0])[:2] + spec["offset_xy"]
        self.phase = "dock"
        try:
            for _ in range(125):
                pos, yaw = self.base_pose()
                angle = math.remainder(math.radians(spec["yaw_deg"]) - yaw, 2 * math.pi)
                if abs(angle) > .18 or abs(pos[0] - station[0]) > .025:
                    raise RuntimeError("Fetch is outside the straight docking lane")
                # Pulling the slider can rotate the free base. Align in place
                # before advancing, with the empty gripper clear of the worktop.
                if abs(angle) > .025:
                    self.speed = 0.
                    yield self.command(turn=float(np.clip(3. * angle, -.20, .20)))
                    continue
                error = pos[1] - station[1]
                if abs(error) < .008:
                    break
                self.speed = float(np.clip(2.5 * error, -.15, .15))
                yield self.command()
        finally:
            self.speed = 0.
        yield from self.wait(8)
        pos, yaw = self.base_pose()
        if (np.linalg.norm(pos[:2] - station) > .02
                or abs(math.remainder(math.radians(spec["yaw_deg"]) - yaw, 2 * math.pi)) > .05):
            raise RuntimeError("Fetch failed to dock")
        return {**self.status(), "station": target}

    def dock(self):
        pos, yaw = self.base_pose()
        if np.linalg.norm(pos[:2] - self.station()) > .02 or abs(yaw + math.pi / 2) > .05:
            yield from self.navigate(self.cabinet_surface)

    def station(self):
        base = array(self.bodies[self.cabinet_surface].get_position_orientation()[0])
        return base[:2] + self.scene.objects[self.cabinet_surface]["approach"]["offset_xy"]

    def move(self, xyz, phase, held=None, speed=.18):
        """Interpolate arm targets, checking the measured endpoint and grip."""
        self.phase = phase
        destination = np.asarray(xyz, dtype=float)
        local_target = self.local(destination)
        yield from self._move_local(local_target, destination, held, speed)
        # The base can yaw slightly while the arm crosses the workcell. Correct
        # a small residual once, only if the world target moved in base space.
        error = np.linalg.norm(self.tip() - destination)
        updated = self.local(destination)
        if (held is not self.cabinet and .008 < error <= .035
                and np.linalg.norm(updated - local_target) > .005):
            yield from self._move_local(updated, destination, held, min(speed, .09))
        if np.linalg.norm(self.tip() - destination) > .015:
            raise RuntimeError(f"Fetch missed {phase}: measured {self.tip()}, expected {destination}")

    def _move_local(self, local_target, destination, held, speed):
        lift = float(self.robot.get_joint_positions()[self.robot.trunk_control_idx][0])
        for goal in segment(self.q, local_target, lift):
            start = self.q
            distance = np.linalg.norm(forward(goal, lift)[0] - forward(start, lift)[0])
            n = max(1, math.ceil(self.freq * max(distance / speed, max(abs(goal - start)) / 1.08)))
            for t in np.linspace(0., 1., n + 1)[1:]:
                self.q = start + t * (goal - start)
                yield self.command()
                if held is not None and not self.holding(held):
                    raise RuntimeError(f"Fetch lost {held.name} during {self.phase}")
                if np.max(abs(self.joints() - self.q)) > .20:
                    raise RuntimeError(f"Fetch arm obstructed during {self.phase}")
        for _ in range(18):
            yield self.command()
            if held is not None and not self.holding(held):
                raise RuntimeError(f"Fetch lost {held.name} settling at {self.phase}")
            if np.linalg.norm(self.tip() - destination) < .004:
                break

    def grasp(self, obj):
        self.grip, self.phase = -1., "grasp"
        for _ in range(30):
            yield self.command()
            if self.holding(obj):
                yield from self.wait(3)
                return
        if not self.holding():
            self.grip = 1.
            yield from self.wait(10)
        raise RuntimeError(f"Could not confirm Fetch grasp on {obj.name}")

    def release(self):
        self.grip, self.phase = 1., "release"
        yield from self.wait(18)
        if self.holding():
            raise RuntimeError("Fetch still holding after release")

    def supported(self, name, surface):
        obj = self.bodies[name]
        for relation in (Touching, OnTop):
            obj.states[relation].clear_cache()
        return obj.states[OnTop].get_value(self.bodies[surface])

    def slide(self, opening):
        if self.holding():
            raise ValueError("Fetch needs an empty gripper for the door")
        yield from self.dock()
        expected = "door_open" if opening else "door_closed"
        if self.public_state()[expected]:
            return self.status()
        if not opening:
            # Stay clear of the worktop as the wrist crosses to the handle.
            origin = array(self.cabinet.get_position_orientation()[0])
            for dx in (.37, .10, -.12):
                if self.tip()[0] > origin[0] + dx:
                    yield from self.move(origin + [dx, .32, 0.], "clear_counter")
            yield from self.dock()
        # The handle is part of the slider link, without a motor. Only contact
        # with Fetch's fingers can move it. Measure the slider before grasping.
        pos, quat = self.panel.get_position_orientation()
        handle = array(pos) + Rotation.from_quat(array(quat)).apply([.020, .044, 0.])
        entry = handle + [0., .085, 0.]
        yield from self.move(entry, "align_handle")
        yield from self.move(handle, "approach_handle", speed=.08)
        yield from self.grasp(self.cabinet)
        travel = self.public_state()["door_travel_m"]
        handle[0] += travel - (.247 if opening else .002)
        yield from self.move(handle, "slide_door", held=self.cabinet, speed=.09)
        yield from self.release()
        yield from self.move(handle + [0., .085, 0.], "leave_handle")
        if not self.public_state()[expected]:
            raise RuntimeError(f"Cabinet jammed before {expected}: {self.public_state()}")
        return self.status()

    def pick(self, name, cabinet):
        if name not in self.scene.by_role("graspable") or self.holding():
            raise ValueError("Pick requires an empty hand and a graspable object")
        if cabinet and not self.public_state()["door_open"]:
            raise RuntimeError("Cabinet opening obstructed by door")
        surface = next((k for k in self.surfaces if (k == self.cabinet_surface) == cabinet
                        and self.supported(name, k)), None)
        if surface is None:
            raise ValueError(f"{name} is not on a reachable surface for this grasp")
        yield from self.dock()
        obj = self.bodies[name]
        target = array(obj.aabb_center)
        if float(obj.aabb_extent[0]) > .087:
            raise ValueError("Object too wide for Fetch")
        if cabinet:
            top = float(obj.aabb[1][2])
            if top + .067 >= float(self.cabinet.get_position_orientation()[0][2]) + .15:
                raise ValueError("Insufficient overhead clearance in cabinet")
        entry = target.copy()
        entry[1] += .24
        yield from self.move(entry, "align_item")
        yield from self.move(target, "approach_item", speed=.10)
        yield from self.grasp(obj)
        target[2] += .055
        yield from self.move(target, "lift_item", held=obj, speed=.09)
        target[1] = entry[1]
        yield from self.move(target, "withdraw_item", held=obj)
        blocked = cabinet and float(obj.aabb[0][1]) <= float(self.panel.get_position_orientation()[0][1])
        if self.supported(name, surface) or blocked:
            raise RuntimeError(f"{name} has not cleared the source")
        return self.status()

    def place(self, name, target):
        obj = self.bodies[name]
        if not self.holding(obj) or target not in self.surfaces:
            raise ValueError("Expected a held object and a reachable surface")
        if target == self.cabinet_surface:
            if not self.public_state()["door_open"]:
                raise RuntimeError("Cabinet opening obstructed by door")
            top = float(self.bodies[target].aabb[1][2]) + float(obj.aabb_extent[2])
            if top + .067 >= float(self.cabinet.get_position_orientation()[0][2]) + .15:
                raise ValueError("Insufficient overhead clearance in cabinet")
        if any(self.supported(other, target) for other in self.scene.by_role("graspable") if other != name):
            raise RuntimeError(f"Occupied target {target}")
        dest = self.bodies[target]
        drop = array(dest.aabb_center)
        drop[2] = float(dest.aabb[1][2]) + float(obj.aabb_extent[2]) / 2 + .006
        hover = drop - (array(obj.aabb_center) - self.tip()) + [0., 0., .05]
        entry = hover.copy()
        entry[1] += .24
        yield from self.move(entry, "cross_to_table", held=obj)
        yield from self.move(hover, "above_destination", held=obj)
        goal = self.tip() + drop - array(obj.aabb_center)
        yield from self.move(goal, "lower_item", held=obj, speed=.09)
        yield from self.release()
        yield from self.move(goal + [0., .23, 0.], "leave_table")
        if not self.supported(name, target):
            raise RuntimeError(f"{name} not resting on {target}")
        return {**self.status(), "placed_on": target}

    def execute_skill(self, skill, arguments):
        if skill == "navigate":
            return (yield from self.navigate(arguments["target"]))
        if skill in ("open_cabinet", "close_cabinet"):
            return (yield from self.slide(skill == "open_cabinet"))
        if skill in ("pick", "pick_from_cabinet"):
            return (yield from self.pick(arguments["target"], skill == "pick_from_cabinet"))
        if skill == "place_on":
            return (yield from self.place(arguments["object"], arguments["target"]))
        if skill == "get_cabinet_state":
            return self.status()
        raise ValueError(f"Unsupported Fetch action: {skill}")
