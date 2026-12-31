"""Forward-facing differential drive on the dedicated inspection lane."""
import math

from .vision import classify


def wrap(angle):
    return math.remainder(angle, math.tau)


class TurtleBotAdapter:
    def __init__(self, env, robot, scene):
        self.robot, self.robot_id = robot, robot.name
        self.home = scene.robots[self.robot_id]["position"][:2]
        station = scene.objects["sign_station"]
        self.station = [x + dx for x, dx in zip(station["simulation"]["position"], station["approach"]["offset_xy"])]
        self.sign = env.scene.object_registry("name", "access_sign")
        self.sensor = robot.sensors[f"{robot.name}:eyes:Camera:0"]
        self.step_count = self.round = 0
        self.phase = self.current_skill = self.current_skill_id = None
        self.speed = self.angular = 0.
        self.reading, self.sample = "unknown", None

    def capture_controls(self):
        return {}

    def restore_controls(self, state):
        self.speed = self.angular = 0.
        self.reading, self.sample = "unknown", None

    def on_reset(self, count):
        # Repeatable test fixture. The classifier has no access to this value.
        colors = ([.015, .9, .015], [.9, .015, .015], [.32, .32, .32])
        next(iter(self.sign.root_link.visual_meshes.values())).color = colors[count % len(colors)]

    def holding(self, obj=None):
        return False

    def controls_idle(self):
        return self.speed == self.angular == 0.

    def base_pose(self):
        pos, q = self.robot.get_position_orientation()
        x, y, z, w = q.tolist()
        return pos.tolist(), math.atan2(2*(x*y + z*w), 1-2*(y*y+z*z))

    def base_velocity_xy(self, yaw):
        return self.speed * math.cos(yaw), self.speed * math.sin(yaw)

    def command(self, v=0., w=0.):
        import torch
        self.speed, self.angular = v, w
        action = torch.zeros(self.robot.action_dim, dtype=torch.float32)
        action[self.robot.controller_action_idx["base"]] = torch.tensor([v, w], dtype=torch.float32)
        return action

    def hold_command(self):
        return self.command()

    def after_step(self):
        self.step_count += 1
        return {"step": self.step_count, "phase": self.phase, "base_command": [self.speed, self.angular]}

    def public_state(self):
        return {"reading": self.reading, "sample_step": self.sample,
                "parked": self.controls_idle() and math.dist(self.base_pose()[0][:2], self.home) < .06}

    def turn(self, goal):
        for _ in range(160):
            error = wrap(goal - self.base_pose()[1])
            if abs(error) < .022:
                return
            yield self.command(0., math.copysign(min(.9, max(.17, 3*abs(error))), error))
        raise RuntimeError("TurtleBot 未能对齐巡检位")

    def drive(self, point):
        for _ in range(300):
            pos, yaw = self.base_pose()
            dx, dy = point[0] - pos[0], point[1] - pos[1]
            d = math.hypot(dx, dy)
            if d < .025:
                break
            err = wrap(math.atan2(dy, dx) - yaw)
            reverse = abs(err) > math.pi / 2
            if reverse:
                err = wrap(err + math.pi)
            v = min(.22, max(.05, d)) * max(0., math.cos(err))
            yield self.command(-v if reverse else v, max(-.85, min(.85, 2.5*err)))
        else:
            raise RuntimeError("巡检车未能驶到目标位置")
        yield from self.turn(0.)
        for _ in range(9):
            yield self.command()
        if math.dist(self.base_pose()[0][:2], point) > .06:
            raise RuntimeError("巡检车停车偏差过大")

    def execute_skill(self, skill, arguments):
        self.phase = skill
        if skill == "navigate":
            if arguments["target"] != "sign_station":
                raise ValueError("只能巡检 sign_station")
            self.reading, self.sample = "unknown", None
            yield from self.drive(self.station)
        elif skill == "rotate_base":
            yield from self.turn(self.base_pose()[1] + math.radians(arguments["angle_deg"]))
            yield self.command()
        elif skill == "return_home":
            yield from self.drive(self.home)
        elif skill == "inspect_sign":
            from behavior_runtime.sim.camera_observation import rgb_frame
            pos, yaw = self.base_pose()
            if math.dist(pos[:2], self.station) > .06 or abs(yaw) > .07:
                raise ValueError("巡检点或朝向不正确")
            self.reading, self.sample = "unknown", None
            samples = []
            for _ in range(3):
                for _ in range(3):
                    yield self.command()
                try:
                    samples.append(classify(rgb_frame(self.sensor)))
                except (RuntimeError, ValueError):
                    samples.append(("unknown", 0.))
            if len({s[0] for s in samples}) == 1:
                self.reading = samples[0][0]
            self.sample = self.step_count
            return {**self.public_state(), "sign": "access_sign", "confidence": min(s[1] for s in samples)}
        else:
            raise ValueError(skill)
        return self.public_state()
