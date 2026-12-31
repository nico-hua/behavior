"""One archived proposal per inference, including rejected proposals."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import time

from central_planner.planner import object_reference_warnings
from model_options import model_result
from .store import write_json


def provenance():
    root = Path(__file__).resolve().parents[1]
    files = [root / "model_options.py"]
    for package in ("central_planner", "behavior_runtime", "robot_agents", "robot_agent"):
        files.extend(p for p in (root / package).rglob("*") if p.suffix in (".py", ".md"))
    digests = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(files)}
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, timeout=2,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        head = None
    return {"git_head": head, "source_sha256": digests}


class Proposal:
    def __init__(self, store, run):
        self.store, self.run = store, run
        self.uid = run["id"]
        self.root = store.directory(self.uid) / "planning"
        self.attempt = len(run["plans"])
        self.folder = self.root / f"attempt_{self.attempt:03d}"
        self.folder.mkdir()
        self.request = None
        self.revisable = False
        self.info = {"attempt": self.attempt, "path": self.folder.name, "valid": None}
        run["plans"].append(self.info)

    def finish_request(self, reply):
        if self.request is not None:
            payload, started = self.request
            self.request = None
            event = model_result("planner", payload, started, reply)
            self.store.emit(self.uid, dict(event, attempt=self.attempt,
                                          phase="revision" if self.attempt else "initial"))

    def record(self, key, data):
        if key == "model_response":
            self.finish_request(data)
        safe = self.store.clean(data, model=True)
        write_json(self.folder / (key + ".json"), safe)
        # Keep the original, documented paths for the first proposal.
        if self.attempt == 0:
            write_json(self.root / (key + ".json"), safe)
        if key == "prompt":
            self.request = data, time.monotonic()
        if key == "model_response" and data.get("choices"):
            self.revisable = True
            try:
                raw = data["choices"][0]["message"]["content"]
                draft = json.loads(raw, parse_constant=lambda x: None)
                json.dumps(draft, allow_nan=False)
            except (TypeError, KeyError, IndexError, ValueError):
                draft = {"invalid": True, "source": "model_response.json"}
            self.record("draft", draft)

    async def generate(self, scene, planner, snapshot, feedback):
        self.store.emit(self.uid, {"event": "planning", "attempt": self.attempt})
        context = scene.context(snapshot)
        if feedback:
            context["current_run"] = feedback
        self.record("input", context)
        write_json(self.folder / "snapshot.json", self.store.clean(snapshot))
        try:
            plan = await planner.generate(self.run["instruction"], context, self.record)
            plan.validate_for(set(scene.robots))
        except ValueError as err:
            message = str(err)[:1024]
            self.info.update(valid=False, error=message)
            self.record("validation", {"ok": False, "error": message})
            raise
        finally:
            self.finish_request(None)
        version = 0 if self.run["plan_version"] is None else self.run["plan_version"] + 1
        dag = plan.model_dump(exclude_none=True)
        self.info.update(valid=True, plan_version=version)
        self.record("dag", dag)
        validation = {"ok": True}
        warnings = object_reference_warnings(plan, context["scene"].get("objects", []))
        if warnings:
            self.info["warnings"] = warnings
            validation["warnings"] = warnings
        self.record("validation", validation)
        write_json(self.root / f"G{version}.json", self.store.clean(dag))
        for node_id, row in self.run["tasks"].items():
            self.run["previous_tasks"].append(dict(row, node_id=node_id))
        self.run.update(plan=dag, plan_version=version, tasks={})
        self.store.save(self.run)
        return plan
