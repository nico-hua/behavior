"""Read configured RGB sensors on the simulator thread."""
from io import BytesIO
import logging

import numpy as np
from PIL import Image


def rgb_frame(sensor):
    """Read the most recent RGB or RGBA render buffer without advancing physics."""
    observations, _ = sensor.get_obs()
    rgb = observations.get("rgb")
    if hasattr(rgb, "detach"):
        rgb = rgb.detach().cpu().numpy()
    pixels = np.asarray(rgb)
    if (pixels.dtype != np.uint8 or pixels.ndim != 3 or not pixels.size
            or pixels.shape[2] not in (3, 4)):
        raise ValueError(f"RGB frame unavailable ({pixels.shape}, {pixels.dtype})")
    return Image.fromarray(pixels[..., :3])


class RobotCameras:
    """Encode the latest rendered frames without advancing the simulation."""

    def __init__(self, robot, cameras):
        self.sensors = {}
        self.unavailable = set()
        for name, spec in cameras.items():
            link = spec["link"]
            key = f"{robot.name}:{link}:Camera:0"
            if key not in robot.sensors:
                raise ValueError(f"Missing configured RGB camera {key}")
            self.sensors[name] = robot.sensors[key]

    def capture(self):
        images = {}
        for name, sensor in self.sensors.items():
            try:
                with BytesIO() as output:
                    rgb_frame(sensor).save(output, format="JPEG", quality=90)
                    images[name] = output.getvalue()
                self.unavailable.discard(name)
            except (RuntimeError, ValueError, TypeError, OSError) as exc:
                # A sensor may briefly have no render buffer. Other observations remain usable.
                if name not in self.unavailable:
                    logging.getLogger(__name__).warning("%s RGB camera unavailable: %s", name, exc)
                    self.unavailable.add(name)
        return images
