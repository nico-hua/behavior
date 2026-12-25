"""Shared fake assignments, VLM tool calls and terminal reports."""
import json

TASK = "1" * 32
REPORT = "report_task_result"


def task(robot="left", uid=TASK):
    return dict(robot_id=robot, task_id=uid, run_id="a" * 32, node_id="move", session="demo",
                description="把杯子放进盒子", dependency_results={"locate": "杯子在白桌上"})


def call(name, uid="call", **args):
    return {"type": "function", "id": uid, "function": {"name": name, "arguments": json.dumps(args)}}


def report(**overrides):
    args = {"task_id": TASK, "success": True, "summary": "放好了", **overrides}
    return call(REPORT, "done", **args)


def reply(*tools):
    message = {"role": "assistant", "content": "已完成" if not tools else None, "tool_calls": list(tools)}
    return {"choices": [{"message": message, "finish_reason": "tool_calls" if tools else "stop"}]}
