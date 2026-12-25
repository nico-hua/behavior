"""Validate and position the shared third-person viewer camera."""
import math


DEFAULT_FOCAL_LENGTH_MM = 12.5


def initial_view(camera_eye=None, camera_target=None, focal_length_mm=DEFAULT_FOCAL_LENGTH_MM):
    """Resolve omitted scene settings identically in the console and simulation."""
    return validate_viewer(camera_eye if camera_eye is not None else [-.64, .85, 1.62],
                           camera_target if camera_target is not None else [.02, -.26, .47],
                           focal_length_mm)


def validate_viewer(camera_eye, camera_target, focal_length_mm=DEFAULT_FOCAL_LENGTH_MM):
    def number(value):
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError("Camera values must be finite numbers")
        return float(value)

    def point(value):
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError("Each camera point must contain three coordinates")
        return [number(v) for v in value]

    eye, target, length = point(camera_eye), point(camera_target), number(focal_length_mm)
    if length <= 0 or math.dist(eye, target) < 1e-6 or not math.isfinite(math.dist(eye, target)):
        raise ValueError("Use distinct camera points and a positive focal length")
    return {"camera_eye": eye, "camera_target": target, "focal_length_mm": length}


def frame_camera(sim, camera_eye=None, camera_target=None, focal_length_mm=DEFAULT_FOCAL_LENGTH_MM, *, warmup=True):
    import numpy as np
    import torch
    from scipy.spatial.transform import Rotation

    camera = sim.viewer_camera
    view = initial_view(camera_eye, camera_target, focal_length_mm)
    eye = np.array(view["camera_eye"])
    forward = np.array(view["camera_target"]) - eye
    forward /= np.linalg.norm(forward)
    # At the zenith the normal world-up reference is parallel to the optical axis.
    right = np.cross(forward, [0., 1., 0.] if abs(forward[2]) > .999999 else [0., 0., 1.])
    right /= np.linalg.norm(right)
    rotation = Rotation.from_matrix(np.column_stack([right, np.cross(right, forward), -forward]))
    camera.focal_length = view["focal_length_mm"]
    camera.set_position_orientation(torch.tensor(eye, dtype=torch.float32),
                                    torch.tensor(rotation.as_quat(), dtype=torch.float32))
    if warmup:
        for _ in range(3):
            sim.render()
