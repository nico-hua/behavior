import re
import unittest
from pathlib import Path

from agent.prompt import SYSTEM
from agent.tools import SCHEMAS


class SystemPromptTests(unittest.TestCase):
    def test_loaded_markdown_lists_all_advertised_object_ids(self):
        path = Path(__file__).resolve().parents[1] / "agent" / "prompts" / "system.md"
        self.assertEqual(SYSTEM, path.read_text(encoding="utf-8"))
        ids_in_table = set(re.findall(r"^\| `([a-z_]+)` \|", SYSTEM, re.MULTILINE))
        target = SCHEMAS["navigate"]["properties"]["target"]
        object_schema = next(option for option in target["anyOf"] if option["type"] == "string")
        self.assertEqual(ids_in_table, {"can", "red_cube", "water_bottle", "blue_table", "brown_table", "trash_bin"})
        self.assertEqual(ids_in_table, set(object_schema["enum"]))

