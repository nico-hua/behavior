"""Read world-frame scene geometry on the simulation thread."""
import math

_NAMED_GEOMETRY = {"blue_table": ("table", "blue"), "brown_table": ("table", "brown"),
                   "red_cube": ("cube", "red")}


def _vector(values):
    return [float(v) for v in values.tolist()] if hasattr(values, "tolist") else list(map(float, values))


def _pose(body):
    position, orientation = body.get_position_orientation(frame="world")
    return {"id": body.name, "position_m": _vector(position),
            "orientation_xyzw": _vector(orientation)}


def read_geometry(env, adapter):
    """Return entries for registered non-robot objects and the current robot base pose."""
    robot_names = {robot.name for robot in env.robots}
    objects = []
    for obj in sorted(env.scene.objects, key=lambda obj: obj.name):
        if obj.name in robot_names:
            continue
        bounds = None
        if not obj.visual_only:
            lower, upper = obj.aabb
            bounds = {"min": _vector(lower), "max": _vector(upper)}
        category, color = _NAMED_GEOMETRY.get(obj.name, (obj.category, None))
        objects.append({**_pose(obj), "category": category,
                        "color": color, "skill_target": obj.name in adapter.objects,
                        "aabb_m": bounds})

    pose = _pose(adapter.robot)
    x, y, z, w = pose["orientation_xyzw"]
    pose["yaw_rad"] = math.atan2(2 * (w*z + x*y), 1 - 2 * (y*y + z*z))
    return objects, pose
