"""Check that onboard camera names and encoded pixels match the HTTP image contract."""
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image

from robot.camera_observation import RobotCameras


class CameraObservationTests(unittest.TestCase):
    def camera(self, value):
        sensor = Mock()
        sensor.get_obs.return_value = ({"rgb": value}, {})
        return sensor

    def test_independent_cameras_and_temporary_missing_frame(self):
        red = np.full((480, 640, 4), [240, 5, 7, 255], dtype=np.uint8)
        blue = np.full((480, 640, 4), [8, 3, 245, 255], dtype=np.uint8)
        head, wrist = self.camera(red), self.camera(blue)
        robot = SimpleNamespace(name="stretch", sensors={"stretch:eef_link:Camera:0": wrist,
                                                          "stretch:eyes:Camera:0": head})
        cameras = RobotCameras(robot)
        frames = cameras.capture()
        for name, channel in (("head", 0), ("wrist", 2)):
            with Image.open(io.BytesIO(frames[name])) as image:
                self.assertEqual((image.format, image.size, image.mode), ("JPEG", (640, 480), "RGB"))
                self.assertGreater(image.getpixel((40, 50))[channel], 225)
        wrist.get_obs.return_value = ({"rgb": np.empty((0,), dtype=np.uint8)}, {})
        self.assertEqual(set(cameras.capture()), {"head"})
        wrist.get_obs.return_value = ({"rgb": blue}, {})
        self.assertEqual(set(cameras.capture()), {"head", "wrist"})
