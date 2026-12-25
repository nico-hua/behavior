"""Run the controller and simulator from the repository root."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The original standalone Stretch packages import agent, api and robot by
# their top-level names. Both entry points must resolve the same modules.
if str(ROOT / "stretch_vlm_agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "stretch_vlm_agent"))
