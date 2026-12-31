"""Interior geometry of the open blue_tote.usda asset, independent of its contents."""
import math


def inside_box(center, half_size, origin, quaternion):
    """Require footprint inside both walls, bottom above floor and centre below rim.

    For an upright bottle the cap can extend above the lip. The measured world
    AABB is conservative when the object itself is rotated.
    """
    q = list(map(float, quaternion))
    norm = math.hypot(*q)
    if not math.isfinite(norm) or norm < 1e-8:
        raise ValueError("Invalid container rotation")
    a, b, c, d = (v / norm for v in q)
    # R(q)^T maps world positions into the container's local frame.
    x, y, z = (float(v) - float(o) for v, o in zip(center, origin))
    local_x = (1-2*(b*b+c*c))*x + 2*(a*b+c*d)*y + 2*(a*c-b*d)*z
    local_y = 2*(a*b-c*d)*x + (1-2*(a*a+c*c))*y + 2*(b*c+a*d)*z
    local_z = 2*(a*c+b*d)*x + 2*(b*c-a*d)*y + (1-2*(a*a+b*b))*z
    dx, dy, dz = map(float, half_size)
    return (abs(local_x) + dx <= .270 and abs(local_y) + dy <= .120
            and -.076 <= local_z - dz and local_z < .080)
