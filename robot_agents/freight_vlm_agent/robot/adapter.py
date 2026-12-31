"""Freight differential drive with a physical tray. Payloads remain free rigid bodies."""
import math

from .drive import DOCK_TOLERANCE, YAW_TOLERANCE, cargo_check, drive_command


class FreightAdapter:
    max_skill_steps = 580

    def __init__(self, env, robot, scene):
        import torch
        from omnigibson.object_states import OnTop, Touching
        from omnigibson.utils.usd_utils import create_joint

        self.robot, self.robot_id = robot, robot.name
        self.frequency = scene.layout["environment"]["action_frequency"]
        self.phase = self.current_skill = self.current_skill_id = None
        self.step_count = 0
        self.base_cmd = (0., 0.)
        self.stations = {}
        bindings = scene.robots[self.robot_id]["workspace"]["bindings"]
        for name in bindings["stations"]:
            spec = scene.objects[name]
            xy = spec["simulation"]["position"][:2]
            self.stations[name] = tuple(a+b for a, b in zip(xy, spec["approach"]["offset_xy"]))
        self.objects = {k: env.scene.object_registry("name", k) for k in scene.by_role("graspable")}
        self.tilts = {k: scene.objects[k].get("max_tilt_deg", 12.) for k in self.objects}
        self.on_top, self.touching = OnTop, Touching
        name = bindings["tray"]
        self.tray = env.scene.object_registry("name", name)
        self.radius = scene.objects[name]["placement_radius_m"]
        base = scene.robots[self.robot_id]["position"]
        self.home = tuple(base[:2])
        tray = scene.objects[name]["simulation"]["position"]
        self.mount = [a - b for a, b in zip(tray, base)]
        # Match the designed mount transform, not the pose of the free tray
        # after the environment's initialization steps. Only the tray is fixed.
        identity = torch.tensor([0., 0., 0., 1.])
        create_joint(
            prim_path=f"{robot.links['base_link'].prim_path}/cargo_mount", joint_type="FixedJoint",
            body0=robot.links["base_link"].prim_path, body1=self.tray.links["base_link"].prim_path,
            joint_frame_in_parent_frame_pos=torch.tensor(self.mount, dtype=torch.float32),
            joint_frame_in_parent_frame_quat=identity,
            joint_frame_in_child_frame_pos=torch.zeros(3), joint_frame_in_child_frame_quat=identity,
            exclude_from_articulation=True)
        # A fixed pedestal can be near a dock by design. Check its gripper
        # against the tray instead of treating the pedestal as a mobile base.
        self.others = [other for other in env.robots if other.name != robot.name]

    def base_pose(self):
        position, quaternion = self.robot.get_position_orientation()
        x, y, z, w = quaternion.tolist()
        yaw = math.atan2(2 * (w*z + x*y), 1 - 2 * (y*y + z*z))
        return position.tolist(), yaw

    def base_velocity_xy(self, yaw):
        return self.base_cmd[0] * math.cos(yaw), self.base_cmd[0] * math.sin(yaw)

    def command(self, speed=0., angular=0.):
        import torch
        self.base_cmd = (float(speed), float(angular))
        action = torch.zeros(self.robot.action_dim, dtype=torch.float32)
        action[self.robot.controller_action_idx["base"]] = torch.tensor(self.base_cmd)
        return action

    def hold_command(self):
        return self.command()

    def holding(self, obj=None):
        # Supported by contact with the tray, never held by a gripper.
        return False

    def capture_controls(self):
        return {"base": self.base_cmd}

    def restore_controls(self, state):
        self.base_cmd = state["base"]

    def controls_idle(self):
        return not any(self.base_cmd)

    def public_state(self):
        xyz, yaw = self.base_pose()
        tray = self.tray.aabb_center.tolist()
        tx, ty, tz = self.mount
        expected = [xyz[0] + tx*math.cos(yaw) - ty*math.sin(yaw),
                    xyz[1] + tx*math.sin(yaw) + ty*math.cos(yaw), xyz[2] + tz]
        distances = {k: math.dist(xyz[:2], xy) for k, xy in self.stations.items()}
        nearest = min(distances, key=distances.get)
        speed = math.hypot(*self.robot.get_linear_velocity().tolist())
        spin = math.hypot(*self.robot.get_angular_velocity().tolist())
        stopped = self.controls_idle() and speed <= .02 and spin <= .1
        docked = stopped and distances[nearest] <= DOCK_TOLERANCE and abs(yaw) <= YAW_TOLERANCE
        cargo = []
        offset = tilt = None
        for key, obj in self.objects.items():
            obj.states[self.touching].clear_cache()
            obj.states[self.on_top].clear_cache()
            if obj.states[self.on_top].get_value(self.tray):
                cargo.append(key)
                offset = math.dist(obj.aabb_center.tolist()[:2], tray[:2])
                x, y, _, _ = obj.get_position_orientation()[1].tolist()
                tilt = math.degrees(math.acos(max(-1., 1 - 2 * (x*x + y*y))))
        return {"dock": nearest if docked else None, "braked": stopped, "dock_error_m": distances[nearest],
                "tray_position_m": tray, "mount_error_m": math.dist(expected, tray),
                "loaded": bool(cargo), "cargo": cargo, "offset_m": offset, "tilt_deg": tilt,
                "speed_m_s": speed}

    def after_step(self):
        self.step_count += 1
        self.last_state = self.public_state()
        return {"step": self.step_count, "phase": self.phase, "base_command": list(self.base_cmd),
                **self.last_state}

    def _check(self, state, expected):
        if not state["mount_error_m"] < .02:
            raise RuntimeError("Freight tray detached or misaligned")
        cargo_check(state, expected, self.radius, self.tilts[expected[0]] if expected else 0.)

    def _drive(self, goal, cargo):
        self.phase = "transport" if cargo else "drive_empty"
        for _ in range(self.max_skill_steps - 20):
            pos, yaw = self.base_pose()
            dx, dy = goal[0] - pos[0], goal[1] - pos[1]
            if math.hypot(dx, dy) <= .015 and abs(yaw) < .025 and abs(self.base_cmd[0]) < .055:
                break
            yield self.command(*drive_command(dx, dy, yaw, self.base_cmd[0], self.frequency))
            self._check(self.last_state, cargo)
        else:
            raise RuntimeError(f"Freight failed to reach {goal}")
        self.phase = "brake"
        for _ in range(12):
            yield self.command()
            self._check(self.last_state, cargo)
        if not self.last_state["braked"]:
            raise RuntimeError("Freight has not stopped")
        return self.last_state

    def execute_skill(self, skill, arguments):
        self.phase = "inspect_tray"
        yield self.command()
        state = self.last_state
        if skill == "get_cargo_state":
            return state
        goal = arguments.get("target")
        cargo = []
        if skill == "transport":
            if not state["braked"] or len(state["cargo"]) != 1:
                raise RuntimeError("Transport requires one supported item and a stationary base")
            cargo = state["cargo"]
        elif skill == "undock":
            if state["dock"] is None:
                raise RuntimeError("Not at a dock")
        elif skill not in ("dock", "navigate", "return_home"):
            raise ValueError(f"Unsupported Freight action: {skill}")
        self._check(state, cargo)
        if skill == "return_home":
            point = self.home
        elif skill == "undock":
            x, y = self.stations[state["dock"]]
            centre = sum(p[0] for p in self.stations.values()) / len(self.stations)
            point = (x + math.copysign(.15, centre - x), y)
        elif goal in self.stations:
            point = self.stations[goal]
        else:
            raise ValueError(f"Unknown freight station: {goal}")
        if state["dock"] != goal or goal is None:
            self.check_departure(state)
        result = yield from self._drive(point, cargo)
        if goal is not None and result["dock"] != goal:
            raise RuntimeError(f"Missed dock {goal}")
        return result

    def check_departure(self, state):
        for other in self.others:
            if "base" in other.controller_action_idx:
                pos = other.get_position_orientation()[0].tolist()
                if math.dist(pos[:2], self.base_pose()[0][:2]) < .80:
                    raise RuntimeError(f"{other.name} within clearance radius")
            for link in getattr(other, "eef_links", {}).values():
                tip = link.get_position_orientation()[0].tolist()
                tray = state["tray_position_m"]
                if math.dist(tip[:2], tray[:2]) < .25 and tip[2] < tray[2] + .35:
                    raise RuntimeError(f"{other.name} arm within tray clearance")
