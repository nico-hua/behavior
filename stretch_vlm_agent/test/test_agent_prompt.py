import re
import unittest
from pathlib import Path

from agent.prompt import SYSTEM
from agent.tools import SCHEMAS


class SystemPromptTests(unittest.TestCase):
    def test_loaded_markdown_lists_all_advertised_object_ids(self):
        path = Path(__file__).resolve().parents[1] / "agent" / "prompts" / "system.md"
        self.assertEqual(SYSTEM, path.read_text(encoding="utf-8"))
        rows = dict(re.findall(r"^\| `([a-z_]+)` \| [^|]+ \| ([^|]+) \|$", SYSTEM, re.MULTILINE))
        stations = set(SCHEMAS["navigate"]["properties"]["target"]["enum"])
        graspable = set(SCHEMAS["pick"]["properties"]["target"]["enum"])
        self.assertEqual(set(rows), stations | graspable)
        self.assertEqual({name for name, role in rows.items() if "导航目标" in role}, stations)
        self.assertEqual({name for name, role in rows.items() if "抓取对象" in role}, graspable)

    def test_prompt_names_navigation_and_both_relative_base_tools(self):
        for tool in ("navigate", "move_base", "rotate_base"):
            with self.subTest(tool=tool):
                self.assertIn(f"`{tool}`", SYSTEM)
