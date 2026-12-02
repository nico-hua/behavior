"""Exercise the observation endpoints through the loopback HTTP listener."""
import http.client
import json
import unittest

from api.robot import SkillAPI


class ObservationHTTPTests(unittest.TestCase):
    def setUp(self):
        self.api = SkillAPI(port=0)
        self.api.start()
        self.addCleanup(self.api.close)

    def get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=3)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def publish(self, sample_id, images):
        stamp = {"sample_id": sample_id, "captured_at": "2026-12-02T00:00:00Z"}
        objects = {**stamp, "objects": [{"id": "blue_table"}]}
        pose = {**stamp, "position_m": [1., 2., 0.]}
        self.api.set_state(ready=True, objects=objects, pose=pose, images=images)
        return objects, pose

    def test_json_and_images_share_a_sample_and_do_not_alias_producer_data(self):
        images = {"head": b"head-image", "wrist": b"wrist-image"}
        objects, pose = self.publish(31, images)
        objects["objects"].clear()
        pose["position_m"].clear()
        images.clear()
        code, _, body = self.get("/scene/objects")
        self.assertEqual((code, json.loads(body)["objects"]), (200, [{"id": "blue_table"}]))
        code, _, body = self.get("/robot/pose")
        self.assertEqual((code, json.loads(body)["position_m"]), (200, [1., 2., 0.]))
        for name in ("head", "wrist"):
            code, headers, body = self.get("/cameras/" + name)
            self.assertEqual((code, body), (200, (name + "-image").encode()))
            self.assertEqual(headers["Content-Type"], "image/jpeg")
            self.assertEqual(headers["X-Sample-Id"], "31")
            self.assertEqual(headers["X-Captured-At"], "2026-12-02T00:00:00Z")
            self.assertEqual(headers["Cache-Control"], "no-store")

    def test_availability_tracks_current_sample_and_reset(self):
        routes = ["/scene/objects", "/robot/pose", "/cameras/head", "/cameras/wrist"]
        self.assertEqual([self.get(p)[0] for p in routes], [503] * 4)
        self.publish(1, {"head": b"a", "wrist": b"b"})
        self.publish(2, {"head": b"new"})
        self.assertEqual([self.get(p)[0] for p in routes], [200, 200, 200, 503])
        self.assertEqual(self.get("/cameras/base")[0], 404)
        self.api._submit({}, operation="reset")
        self.assertEqual([self.get(p)[0] for p in routes], [503] * 4)
        self.api.set_state(ready=False)
        self.api.run_one(None, reset=lambda: {})
        self.api.set_state(ready=True)
        self.assertEqual([self.get(p)[0] for p in routes], [503] * 4)
        self.publish(3, {"head": b"c", "wrist": b"d"})
        self.assertEqual(self.get("/cameras/wrist")[2], b"d")
