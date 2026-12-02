import json
import tempfile
import unittest
from pathlib import Path

from agent.robot_trace import ActionRecorder


class ActionTraceTests(unittest.TestCase):
    def test_archives_only_evidence_for_the_executed_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = root / 'sessions' / 'session-one'
            session.mkdir(parents=True)
            (session / 'skill_events.jsonl').write_text('{"skill_id":"other"}\n{"skill_id":"my-skill","phase":"approach"}\n')
            (session / 'physical_checks.jsonl').write_text('{"skill_id":"my-skill","after":{"holding_can":true}}\n')
            task = root / 'task'
            task.mkdir()
            rec = ActionRecorder(task, session.parent)
            row = {"id": "api-id", "result": {"skill_id": "my-skill"}}
            rec.record('session-one', row)
            data = json.loads((task / 'robot_actions.jsonl').read_text())
            self.assertEqual(data["action"], row)
            self.assertEqual([e["phase"] for e in data["skill_events"]], ["approach"])
            self.assertTrue(data["physical_checks"][0]["after"]["holding_can"])
            rec.record('../../wrong', {"id": "unknown", "result": None})
            self.assertEqual(len((task / 'robot_actions.jsonl').read_text().splitlines()), 2)
