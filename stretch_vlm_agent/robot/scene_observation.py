"""Read world-frame scene geometry on the simulation thread."""
import math

_NAMED_GEOMETRY = {"blue_table": ("table", "blue"), "brown_table": ("table", "brown")}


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

    return objects, robot_pose(adapter.robot)


def robot_pose(robot):
    pose = _pose(robot)
    x, y, z, w = pose["orientation_xyzw"]
    pose["yaw_rad"] = math.atan2(2 * (w*z + x*y), 1 - 2 * (y*y + z*z))
    return pose


def world_objects(scene, objects, adapters):
    """Only objects from the catalog are exposed. Relationships are current OG states."""
    from omnigibson.object_states import Inside, OnTop, Touching

    rows = []
    surfaces, containers = scene.by_role("surface"), scene.by_role("container")
    for name, spec in scene.objects.items():
        obj = objects[name]
        row = {**_pose(obj), "roles": spec["roles"], "name": spec["name"],
               "category": spec["simulation"].get("category", obj.category),
               "on": [], "inside": [], "held_by": None}
        if "graspable" in spec["roles"] or spec["initial_relations"]:
            row.update(aabb_center_m=_vector(obj.aabb_center),
                       linear_velocity_m_s=_vector(obj.get_linear_velocity()),
                       angular_velocity_rad_s=_vector(obj.get_angular_velocity()))
            for state in (Touching, OnTop, Inside):
                obj.states[state].clear_cache()
            row["on"] = [k for k in surfaces if name != k and obj.states[OnTop].get_value(objects[k])]
            row["inside"] = [k for k in containers if name != k and obj.states[Inside].get_value(objects[k])]
            row["held_by"] = next((rid for rid, a in adapters.items() if a.holding(obj)), None)
        rows.append(row)
    return rows
