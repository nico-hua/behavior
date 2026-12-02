"""Load the Markdown system message used for every Stretch task."""
from pathlib import Path


SYSTEM = (Path(__file__).with_name("prompts") / "system.md").read_text(encoding="utf-8")

