"""Read the mounted Stretch RGB sensors on the simulator thread."""
from io import BytesIO
import logging

import numpy as np
from PIL import Image


class RobotCameras:
    """Encode the latest rendered frames without advancing the simulation."""

    def __init__(self, robot, cameras=None):
        self.sensors = {}
        self.unavailable = set()
        mounts = cameras if cameras is not None else {"head": {"link": "eyes"}, "wrist": {"link": "eef_link"}}
        for name, spec in mounts.items():
            link = spec["link"]
            key = f"{robot.name}:{link}:Camera:0"
            if key not in robot.sensors:
                raise ValueError(f"Missing configured RGB camera {key}")
            self.sensors[name] = robot.sensors[key]

    def capture(self):
        images = {}
        for name, sensor in self.sensors.items():
            try:
                obs, _ = sensor.get_obs()
                pixels = obs.get("rgb")
                if hasattr(pixels, "detach"):
                    pixels = pixels.detach().cpu().numpy()
                pixels = np.asarray(pixels)
                if (pixels.dtype != np.uint8 or pixels.ndim != 3 or pixels.size == 0
                        or pixels.shape[2] not in (3, 4)):
                    raise ValueError(f"RGB frame unavailable ({pixels.shape}, {pixels.dtype})")
                with BytesIO() as output:
                    Image.fromarray(pixels[..., :3]).save(output, format="JPEG", quality=90)
                    images[name] = output.getvalue()
                self.unavailable.discard(name)
            except (RuntimeError, ValueError, TypeError, OSError) as exc:
                # A sensor may briefly have no render buffer. Other observations remain usable.
                if name not in self.unavailable:
                    logging.getLogger(__name__).warning("%s RGB camera unavailable: %s", name, exc)
                    self.unavailable.add(name)
        return images
