"""Movable props and planar placement geometry for the Stretch workstation."""
import math


INITIAL_TABLES = {"can": "blue_table", "water_bottle": "brown_table"}
NAVIGATION_STATIONS = ("blue_table", "brown_table", "trash_bin")
FIXTURE_NAMES = NAVIGATION_STATIONS
TABLE_ALIASES = {"source_table": "blue_table", "target_table": "brown_table"}


def navigation_station(target, stations=None):
    """Resolve the navigation goal before allocating or executing a robot action."""
    if isinstance(target, str):
        station = TABLE_ALIASES.get(target, target) if stations is None else target
        if station in (NAVIGATION_STATIONS if stations is None else stations):
            return station
    raise ValueError("navigate.target must be one of " + ", ".join(NAVIGATION_STATIONS if stations is None else stations))


def read_prop_relations(obj, tables, trash_bin):
    """Sample the prop's current table contacts and containment after physics has settled."""
    from omnigibson.object_states import Inside, OnTop, Touching

    # These kinematic states can reuse a pre-move sample if a body moved and
    # fell asleep between reads. OnTop itself also queries the Touching cache.
    for state in (Touching, OnTop, Inside):
        obj.states[state].clear_cache()
    return {"on_tables": [name for name, table in tables.items() if obj.states[OnTop].get_value(table)],
            "inside_trash_bin": bool(obj.states[Inside].get_value(trash_bin))}


def table_drop_point(table_bounds, held_extent, held_xy, arm_xy, obstacles):
    """Find a clear footprint on the tabletop along the telescopic arm's line of motion."""
    lower, upper = table_bounds
    center = tuple((a + b) / 2 for a, b in zip(lower[:2], upper[:2]))
    along = sum((goal - start) * direction for goal, start, direction in zip(center, held_xy, arm_xy))
    origin = tuple(start + along * direction for start, direction in zip(held_xy, arm_xy))
    half = [span / 2 for span in held_extent[:2]]
    # Clear the table edge, neighbouring objects and the controller's position tolerance.
    margin = .02
    step = .025
    reach = math.hypot(upper[0] - lower[0], upper[1] - lower[1])
    for i in range(math.ceil(reach / step) + 1):
        for offset in ((0.,) if i == 0 else (-i * step, i * step)):
            point = tuple(value + offset * direction for value, direction in zip(origin, arm_xy))
            if any(point[j] - half[j] < lower[j] + margin or point[j] + half[j] > upper[j] - margin
                   for j in range(2)):
                continue
            if any(top[2] >= upper[2] - margin and bottom[2] <= upper[2] + held_extent[2] + margin
                   and all(point[j] + half[j] + margin >= bottom[j] and point[j] - half[j] - margin <= top[j]
                           for j in range(2)) for bottom, top in obstacles):
                continue
            return point
    raise ValueError("No clear tabletop placement within reach from the current base pose")


def grasp_height(bottom, top):
    """Aim higher on short props so the wrist clears the supporting surface."""
    center = (bottom + top) / 2
    return max(center, min(bottom + .065, top - .008))
