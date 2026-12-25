"""Exercise a running, idle fleet simulation with local scripted model responses.

Run from the repository root:
python -m tests.verify_fleet_sim --scene configs/scenes/rs_int_dual.yaml --records PATH

Only the heads move. No reset, external model calls or persistent controller database.
The simulator retains its own action evidence in the current session.
"""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from behavior_runtime.api import create_app
from behavior_runtime.config import load_scene
from central_planner.fleet import Planner
from agent.main import AgentConfig


OBSERVE = "请各机器人将头部转向夹爪，随后汇总结果。"
FAIL = "验证一次受控失败及后继停派。"
REASON = "受控失败，无需操作机器人"
REPORT = "report_task_result"
LOOK = "look_at_gripper"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def completion(content=None, tool=None, **args):
    message = {"role": "assistant", "content": content}
    if tool:
        message["tool_calls"] = [{"id": uuid4().hex, "type": "function", "function": {
            "name": tool, "arguments": json.dumps(args, ensure_ascii=False)}}]
    return {"choices": [{"finish_reason": "tool_calls" if tool else "stop", "message": message}]}


@contextmanager
def models(robots):
    """Synchronize the initial model calls to exercise parallel worker dispatch."""
    barrier = threading.Barrier(len(robots), timeout=30)
    roots = [{"id": f"look_{i}", "robot_id": rid, "description": LOOK} for i, rid in enumerate(robots)]
    cases = {
        OBSERVE: roots + [{"id": "join", "robot_id": robots[0], "description": "汇总",
                           "depends_on": [node["id"] for node in roots]}],
        FAIL: [{"id": "failure", "robot_id": robots[0], "description": FAIL},
               {"id": "blocked", "robot_id": robots[-1], "description": "禁止执行", "depends_on": ["failure"]}],
    }

    def reply(payload):
        messages = payload["messages"]
        request = json.loads(messages[1]["content"])
        if payload["model"] == "planner":
            check([r["id"] for r in request["robots"]] == robots, "Planner robot list mismatch")
            return completion(json.dumps({"tasks": cases[request["instruction"]]}))

        tools = {t["function"]["name"]: t["function"] for t in payload["tools"]}
        tid, = tools[REPORT]["parameters"]["properties"]["task_id"]["enum"]
        if request["description"] == FAIL:
            return completion(tool=REPORT, task_id=tid, success=False, summary="失败", failure_reason=REASON)
        if request["description"] == "汇总":
            deps = request["dependency_results"]
            check(set(deps) == {n["id"] for n in roots}, "Incomplete dependency set")
            summary = " | ".join(deps[n["id"]]["summary"] for n in roots)
            return completion(tool=REPORT, task_id=tid, success=True, summary=summary)
        check(request["description"] == LOOK, "A skipped node was dispatched")
        feedback = [m for m in messages if m["role"] == "tool"]
        if not feedback:
            check(LOOK in tools, "Missing head tool")
            barrier.wait()
            return completion(tool=LOOK)
        result = json.loads(feedback[-1]["content"])
        if result["status"] != "succeeded" or not result.get("action_id"):
            return completion(tool=REPORT, task_id=tid, success=False, summary="动作失败",
                              failure_reason=str(result))
        return completion(tool=REPORT, task_id=tid, success=True, summary=LOOK + " " + result["action_id"])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return self.send_error(404)
            body = self.rfile.read(int(self.headers["Content-Length"]))
            try:
                data = json.dumps(reply(json.loads(body))).encode()
            except Exception:
                self.send_error(500)
                raise
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            barrier.abort()
            server.shutdown()
            thread.join()


def submit(client, instruction):
    response = client.post("/tasks", json={"task": instruction})
    check(response.status_code == 202, response.text)
    path = response.headers["Location"]
    limit = time.monotonic() + 240
    while time.monotonic() < limit:
        run = client.get(path).raise_for_status().json()
        if run["status"] not in ("running", "planning", "cancelling"):
            return run, client.get(path + "/events").raise_for_status().json()["events"]
        time.sleep(.1)
    client.post(path + "/cancel")
    raise TimeoutError(f"Controller timed out for {path}")


def evidence(directory, run, events, key, rid):
    row = run["tasks"][key]
    check(row["robot_id"] == rid, f"Wrong robot for {key}")
    tid = row["task_id"]
    result, = [e for e in events if e["task_id"] == tid and e["event"] == "tool_result"]
    check(result["tool"] == LOOK and result["status"] == "succeeded", result)
    aid = result["action_id"]
    check(row["summary"] == LOOK + " " + aid, f"Missing action result in report for {tid}")
    path = directory / "tasks" / tid / "trajectory.jsonl"
    samples = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    expected = {"session": run["session"], "run_id": run["id"], "node_id": key,
                "task_id": tid, "robot_id": rid, "action_id": aid, "skill": LOOK}
    check(samples and all(expected.items() <= s.items() for s in samples), f"Mismatched trajectory {path}")
    ticks = [s["tick"] for s in samples]
    check(ticks == sorted(set(ticks)), f"Out-of-order samples {path}")
    return {**expected, "ticks": [ticks[0], ticks[-1]], "samples": len(samples)}


def verify(scene, records, sim_url="http://127.0.0.1:18765"):
    state = httpx.get(sim_url + "/scene/state", timeout=5, trust_env=False).raise_for_status().json()
    session = state["session"]
    directory = records / "sessions" / session
    check(directory.is_dir(), f"Check --records, session directory missing: {directory}")
    robots = list(scene.robots)
    check(set(robots) == set(state["robots"]) and scene.digest == state["digest"], "Wrong live scene")
    with tempfile.TemporaryDirectory() as tmp, models(robots) as url, \
            patch.dict(os.environ, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1"):
        planner = Planner(url, "planner", "loopback-only")
        config = AgentConfig(url, "worker", "loopback-only", max_steps=1, task_timeout=100, runs_dir=Path(tmp))
        app = create_app(scene, Path(tmp), planner=planner, config=config, session=session, sim_url=sim_url)
        with TestClient(app) as client:
            health = client.get("/health").raise_for_status().json()
            check(health["ready"], health)
            run, events = submit(client, OBSERVE)
            check(run["status"] == "succeeded" and run["session"] == session, run)
            actions = [evidence(directory, run, events, f"look_{i}", rid) for i, rid in enumerate(robots)]
            expected = " | ".join(LOOK + " " + action["action_id"] for action in actions)
            check(run["tasks"]["join"]["summary"] == expected, "Wrong dependency summaries")
            failed, history = submit(client, FAIL)
            check(failed["status"] == "failed" and failed["tasks"]["failure"]["failure_reason"] == REASON
                  and failed["tasks"]["blocked"]["status"] == "skipped"
                  and not any(e.get("node_id") == "blocked" and e.get("status") == "running" for e in history),
                  failed)
            return {"session": session, "actions": actions, "join": expected, "failure_stop": "passed"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", required=True, type=Path)
    parser.add_argument("--records", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(load_scene(args.scene), args.records), ensure_ascii=False, indent=2))
