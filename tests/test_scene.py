import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ONE = ROOT / "configs/scenes/rs_int.yaml"
TWO = ROOT / "configs/scenes/rs_int_dual.yaml"


class SceneTests(unittest.TestCase):
    def test_single_stretch_scene(self):
        from behavior_runtime.config import load_scene
        scene = load_scene(ONE)
        config = scene.og_config()
        self.assertEqual(config["scene"]["scene_model"], "Rs_int")
        self.assertEqual([item["name"] for item in config["objects"]], list(scene.objects))
        robot, = config["robots"]
        self.assertEqual(robot["model"], "stretch")
        self.assertEqual(robot["name"], "robot_1")
        self.assertEqual(robot["position"], [-.85, 0., .02])
        self.assertEqual(robot["orientation"], [0., 0., 0., 1.])
        self.assertEqual(config["env"]["action_frequency"], 30)
        self.assertEqual(scene.by_role("graspable"), ["can", "water_bottle"])
        self.assertEqual(set(scene.by_role("surface")), {"blue_table", "brown_table"})
        self.assertEqual(len(scene.profiles["stretch"]["skills"]), 11)

    def test_dual_agents_and_live_state(self):
        from behavior_runtime.config import load_scene
        scene = load_scene(TWO)
        self.assertGreater(scene.stream["focal_length_mm"], 0)
        self.assertEqual(list(scene.robots), ["robot_1", "robot_2"])
        self.assertEqual([r["name"] for r in scene.og_config()["robots"]], ["robot_1", "robot_2"])
        self.assertNotEqual(scene.digest, load_scene(ONE).digest)
        context = scene.context({"robots": {k: {"busy": False} for k in scene.robots},
                                 "objects": [{"id": "can", "on": ["brown_table"]}]})
        can = next(o for o in context["scene"]["objects"] if o["id"] == "can")
        self.assertEqual(can["on"], ["brown_table"])
        self.assertNotIn("initial_relations", can)
        self.assertNotIn("simulation", context["robot_types"]["stretch"])

    def test_dual_workstations_allow_simultaneous_approach(self):
        from behavior_runtime.config import load_scene
        scene = load_scene(TWO)
        left, right = (scene.objects[key]["simulation"]["position"] for key in ("blue_table", "brown_table"))
        self.assertGreater(right[0] - left[0], .65)

    def test_invalid_viewer(self):
        from behavior_runtime.config import Layout
        data = yaml.safe_load(TWO.read_bytes())
        for view in ({"focal_length_mm": 0}, {"camera_eye": [0,0,0], "camera_target": [0,0,0]}):
            with self.assertRaises(ValueError):
                Layout.model_validate(dict(data, stream=view))

    def test_bad_config_before_start(self):
        from behavior_runtime.config import load_scene
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scene.yaml"
            for mistake in ("duplicate", "unknown", "bad_role", "type", "path"):
                with self.subTest(mistake=mistake):
                    data = yaml.safe_load(ONE.read_bytes())
                    if mistake == "duplicate":
                        data["robots"].append(data["robots"][0])
                    elif mistake == "unknown":
                        data["objects"][1]["initial_relations"] = {"on": "missing"}
                    elif mistake == "bad_role":
                        data["objects"][1]["initial_relations"] = {"on": "trash_bin"}
                    elif mistake == "type":
                        data["robots"][0]["type"] = "absent"
                    else:
                        data["robots"][0]["id"] = "../other"
                    path.write_text(yaml.safe_dump(data), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_scene(path)
