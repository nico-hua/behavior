"""Optional JPEG of the existing third-person Isaac viewer; call on the Kit thread."""
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from .camera_observation import rgb_frame


class OverviewWriter:
    def __init__(self, destination):
        self.destination = Path(destination)
        self._warned = False

    def capture(self, viewer_camera):
        """Atomically publish the last rendered RGB frame; never step or render the sim."""
        temporary = None
        try:
            image = rgb_frame(viewer_camera)
            self.destination.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.destination.parent, prefix=".overview-",
                                    suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                image.save(stream, "JPEG", quality=90)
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
