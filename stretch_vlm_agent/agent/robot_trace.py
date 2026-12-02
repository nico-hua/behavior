"""Copy exact robot action evidence into its owning Agent task."""
import json
import os
from pathlib import Path
import re


class ActionRecorder:
    def __init__(self, task_dir, sessions=None):
        self.log = Path(task_dir) / "robot_actions.jsonl"
        self.sessions = sessions or Path(__file__).resolve().parents[1] / "records" / "sessions"
        self.offsets = {}

    def _logs(self, session):
        if not isinstance(session, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", session):
            return {}
        directory = self.sessions / session
        return {name: directory / (name + ".jsonl") for name in ("skill_events", "physical_checks")}

    def begin(self, session):
        self.offsets.clear()
        for path in self._logs(session).values():
            try:
                self.offsets[path] = path.stat().st_size
            except FileNotFoundError:
                pass

    def record(self, session, action):
        skill_id = (action.get("result") or {}).get("skill_id")
        entry = {"session": session, "action": action, "skill_events": [], "physical_checks": []}
        if skill_id:
            for name, path in self._logs(session).items():
                try:
                    with path.open("rb") as log:
                        log.seek(self.offsets.get(path, 0))
                        for line in log:
                            if line.endswith(b"\n"):
                                event = json.loads(line)
                                if event.get("skill_id") == skill_id:
                                    entry[name].append(event)
                except FileNotFoundError:
                    pass
        with self.log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
            log.flush()
            os.fsync(log.fileno())
