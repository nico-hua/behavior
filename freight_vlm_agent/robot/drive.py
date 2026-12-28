"""Feedback control for a straight two-dock aisle aligned with the X axis."""
import math


DOCK_TOLERANCE = .025
YAW_TOLERANCE = .045
MAX_ACCELERATION = .28


def drive_command(error_x, error_y, yaw, speed, frequency):
    """Travel either direction without turning the cargo through 180 degrees."""
    if not all(map(math.isfinite, (error_x, error_y, yaw, speed))):
        raise ValueError("Freight pose or command is not finite")
    if abs(error_y) > .075 or abs(yaw) > .32:
        raise RuntimeError("Freight has left its calibrated transport lane")
    distance = abs(error_x)
    desired = min(.155, math.sqrt(2 * MAX_ACCELERATION * max(0., distance - .007)))
    desired = math.copysign(desired, error_x)
    dv = MAX_ACCELERATION / frequency
    speed += min(dv, max(-dv, desired - speed))
    target_yaw = math.copysign(1., error_x) * 2.6 * error_y if distance > .1 else 0.
    return speed, max(-.28, min(.28, 3.0 * (target_yaw - yaw)))


def cargo_check(state, expected, radius, max_tilt):
    """Check the measured support, not a logical loaded flag."""
    if state["cargo"] != expected:
        raise RuntimeError(f"Tray load changed: expected {expected}, measured {state['cargo']}")
    if expected:
        if not state["offset_m"] <= radius:
            raise RuntimeError(f"Cargo slipped off centre: {state['offset_m']:.3f} m")
        if not state["tilt_deg"] <= max_tilt:
            raise RuntimeError(f"Cargo tilted {state['tilt_deg']:.2f} degrees")
