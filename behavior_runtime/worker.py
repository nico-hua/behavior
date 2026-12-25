"""A robot-scoped synchronous worker for the in-process fleet scheduler."""
import json

from agent.loop import run_task
from agent.robot_client import RobotClient

from . import ROOT
from .skills import function_tools, validate_arguments


_REPORT = "report_task_result"


def _report_tool(task_id):
    return {"type": "function", "function": {
        "name": _REPORT,
        "description": "向中心上报本次子任务的最终结果并结束。失败时必须提供具体原因。",
        "parameters": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "task_id": {"type": "string", "enum": [task_id]},
                "success": {"type": "boolean"},
                "summary": {"type": "string", "description": "完成情况或观察结果"},
                "failure_reason": {"type": "string", "description": "失败时填写。成功时省略或传空字符串。"},
            },
            "required": ["task_id", "success", "summary"],
        },
    }}


def _unique_fields(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("工具参数中存在重复字段")
    return data


class _Assignment:
    """The active tool set and terminal report are private to a single dispatch."""
    report_name = _REPORT

    def __init__(self, worker, task):
        self.worker = worker
        self.session = task["session"]
        self.task_id = task["task_id"]
        self.report_tool = _report_tool(self.task_id)
        self.tools = [*worker.tools, self.report_tool]
        self.system = worker.system + f"\n当前 task_id = {self.task_id}"

    def parse(self, call):
        function = call["function"]
        name = function["name"]
        raw = function.get("arguments")
        if not isinstance(raw, str):
            raise ValueError("工具参数必须是 JSON 对象")
        args = json.loads(raw, object_pairs_hook=_unique_fields)
        if name != _REPORT:
            return name, validate_arguments(self.worker.scene, self.worker.robot_type, name, args,
                                            robot_id=self.worker.robot_id)
        schema = self.report_tool["function"]["parameters"]
        if (not isinstance(args, dict) or set(args) - schema["properties"].keys()
                or set(schema["required"]) - args.keys() or args.get("task_id") != self.task_id):
            raise ValueError("上报缺少必要字段、含未知字段或 task_id 不匹配")
        success, summary, reason = args["success"], args["summary"], args.get("failure_reason", "")
        if (type(success) is not bool or not isinstance(summary, str) or not summary.strip()
                or not isinstance(reason, str) or bool(reason.strip()) == success):
            raise ValueError("上报须包含布尔 success、非空 summary，且仅失败时填写具体 failure_reason")
        return name, {"task_id": self.task_id, "success": success,
                      "summary": summary.strip(), "failure_reason": reason.strip()}


class VLMWorker:
    """The scheduler serializes dispatches for this robot. Each run starts clean."""
    prompt_path: str

    def __init__(self, robot_id, scene, config, sim_url):
        self.robot_id = robot_id
        self.scene = scene
        self.config = config
        self.url = f"{sim_url.rstrip('/')}/robots/{robot_id}"
        robot = scene.robots[robot_id]
        self.robot_type = robot["type"]
        profile = scene.profiles[self.robot_type]
        self.cameras = tuple(profile.get("cameras", ("head", "wrist")))
        self.tools = function_tools(scene, self.robot_type, robot_id=robot_id)
        context = {
            "robot_id": robot_id, "description": robot.get("description", ""),
            "limitations": profile["limitations"],
            "objects": {key: {k: obj[k] for k in ("name", "description", "roles") if k in obj}
                        for key, obj in scene.objects.items()},
        }
        if "workspace" in robot:
            context["workspace"] = robot["workspace"]
        prompt = (ROOT / self.prompt_path).read_text(encoding="utf-8")
        self.system = prompt + "\n## 当前机器人和场景物体\n" + json.dumps(context, ensure_ascii=False)

    def run(self, task, cancel, archive, emit):
        def stopped(status, reason):
            return {"task_id": task["task_id"], "status": status, "success": False,
                    "summary": "", "failure_reason": reason}

        if task["robot_id"] != self.robot_id:
            return stopped("failed", "wrong_robot")
        context = {k: task[k] for k in ("run_id", "node_id", "task_id", "session")}
        client = RobotClient(self.url, context=context, cameras=self.cameras,
                             skills={tool["function"]["name"] for tool in self.tools})
        client.set_cancel_event(cancel)
        goal = {"description": task["description"], "dependency_results": task.get("dependency_results", {})}
        if task.get("placement"):
            goal["placement"] = task["placement"]
        instruction = json.dumps(goal, ensure_ascii=False)
        result = run_task(self.config, client, instruction, emit, archive, assignment=_Assignment(self, task))
        if "report" in result:
            return result["report"] | {"status": result["status"]}
        reason = result.get("error") or result.get("answer") or "missing_report"
        if result["status"] == "unknown" or reason == "unknown_action_result":
            return stopped("unknown", reason)
        return stopped("cancelled" if result["status"] == "cancelled" else "failed", reason)


class StretchWorker(VLMWorker):
    prompt_path = "stretch_vlm_agent/agent/prompts/assigned.md"


class FrankaWorker(VLMWorker):
    prompt_path = "franka_vlm_agent/agent/prompts/assigned.md"
