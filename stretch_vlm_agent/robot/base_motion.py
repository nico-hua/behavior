"""Argument contract for body-relative, bounded differential-drive adjustments."""

# skill: (field, minimum magnitude, maximum magnitude, unit and sign convention)
BASE_MOTIONS = {
    "move_base": ("distance_m", .10, .20, "以动作开始时的车头朝向为基准，单位米，正值前进，负值后退。"),
    "rotate_base": ("angle_deg", 5, 30, "相对动作开始时的车身朝向，单位度，正值左转，负值右转。"),
}


def base_motion_properties(skill):
    field, low, high, meaning = BASE_MOTIONS[skill]
    return {field: {"type": "number", "description": meaning,
                    "anyOf": [{"minimum": -high, "maximum": -low},
                              {"minimum": low, "maximum": high}]}}


def base_motion_target(step):
    skill = step["skill"]
    field, low, high, _ = BASE_MOTIONS[skill]
    if set(step) != {"skill", field}:
        raise ValueError(f"{skill} expects exactly one parameter: {field}")
    value = step[field]
    if type(value) not in (int, float) or not low <= abs(value) <= high:
        raise ValueError(f"{field} must be a signed number with magnitude from {low} to {high}")
    return {field: float(value)}
