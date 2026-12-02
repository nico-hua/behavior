"""Optional JPEG of the existing third-person Isaac viewer; call on the Kit thread."""
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PIL import Image


class OverviewWriter:
    def __init__(self, destination):
        self.destination = Path(destination)
        self._warned = False

    def capture(self, viewer_camera):
        """Atomically publish the last rendered RGB frame; never step or render the sim."""
        temporary = None
        try:
            observations, _ = viewer_camera.get_obs()
            rgb = observations["rgb"]
            if hasattr(rgb, "detach"):
                rgb = rgb.detach().cpu().numpy()
            pixels = np.asarray(rgb)
            if (pixels.dtype != np.uint8 or pixels.ndim != 3 or not pixels.size
                    or pixels.shape[2] not in (3, 4)):
                raise ValueError(f"Invalid RGB frame {pixels.shape} ({pixels.dtype})")
            self.destination.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.destination.parent, prefix=".overview-",
                                    suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                Image.fromarray(pixels[:, :, :3]).save(stream, "JPEG", quality=90)
            temporary.replace(self.destination)
            self._warned = False
            return True
        except (KeyError, RuntimeError, TypeError, ValueError, OSError) as exc:
            if not self._warned:
                logging.getLogger(__name__).warning("Third-person frame unavailable: %s", exc)
            self._warned = True
            return False
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink(missing_ok=True)
