"""Read world-frame scene geometry on the simulation thread."""
import math
from pathlib import Path

from .geometry import inside_box


def _vector(values):
    return [float(v) for v in values.tolist()] if hasattr(values, "tolist") else list(map(float, values))


def _pose(body):
    position, orientation = body.get_position_orientation(frame="world")
    return {"id": body.name, "position_m": _vector(position),
            "orientation_xyzw": _vector(orientation)}


def robot_pose(robot):
    pose = _pose(robot)
    x, y, z, w = pose["orientation_xyzw"]
    pose["yaw_rad"] = math.atan2(2 * (w*z + x*y), 1 - 2 * (y*y + z*z))
    return pose


def contains(item, container, config, state):
    # OG's general Inside state cannot infer the open interior of this USD.
    if Path(config.get("usd_path", "")).name == "blue_tote.usda":
        return inside_box(_vector(item.aabb_center), [v / 2 for v in _vector(item.aabb_extent)],
                          *container.get_position_orientation())
    return bool(item.states[state].get_value(container))


def world_objects(scene, objects, adapters):
    """Only objects from the catalog are exposed. Relationships are current OG states."""
    from omnigibson.object_states import Inside, OnTop, Touching

    rows = []
    surfaces, containers = scene.by_role("surface"), scene.by_role("container")
    for name, spec in scene.objects.items():
        obj = objects[name]
        row = {**_pose(obj), "roles": spec["roles"], "name": spec["name"],
               "category": spec["simulation"].get("category", obj.category),
               "aabb_center_m": _vector(obj.aabb_center), "aabb_extent_m": _vector(obj.aabb_extent),
               "on": [], "inside": [], "held_by": None}
        if "observable" in spec["roles"] and getattr(obj, "n_joints", 0):
            row["joint_positions"] = _vector(obj.get_joint_positions())
        if "graspable" in spec["roles"] or spec["initial_relations"]:
            row.update(linear_velocity_m_s=_vector(obj.get_linear_velocity()),
                       angular_velocity_rad_s=_vector(obj.get_angular_velocity()))
            for state in (Touching, OnTop, Inside):
                obj.states[state].clear_cache()
            row["on"] = [k for k in surfaces if name != k and obj.states[OnTop].get_value(objects[k])]
            row["inside"] = [k for k in containers if name != k
                             and contains(obj, objects[k], scene.objects[k]["simulation"], Inside)]
            row["held_by"] = next((rid for rid, a in adapters.items() if a.holding(obj)), None)
        rows.append(row)
    return rows
