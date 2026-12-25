"""Agent-directed DAGs for a shared, in-process robot fleet."""
from collections.abc import Callable
from graphlib import CycleError, TopologicalSorter
import json
import math
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pydantic import Field, model_validator

from model_options import ModelOptions
from .fleet_scheduler import execute
from .models import ID, Record, Text

__all__ = ["Node", "Plan", "Planner", "execute"]


class Placement(Record):
    """Physical postcondition for a node that delivers an object onto a surface."""
    object: ID
    target: ID


class Node(Record):
    id: ID
    robot_id: ID
    description: Text
    depends_on: list[ID] = Field(default_factory=list)
    placement: Placement | None = None


class Plan(Record):
    tasks: list[Node] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def check_graph(self):
        graph = {node.id: node.depends_on for node in self.tasks}
        if len(graph) != len(self.tasks):
            raise ValueError("节点 ID 重复")
        for key, parents in graph.items():
            if len(set(parents)) != len(parents):
                raise ValueError(f"{key} 包含重复依赖")
            missing = set(parents) - graph.keys()
            if missing:
                raise ValueError(f"{key} 依赖不存在的节点 {sorted(missing)}")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError(f"任务依赖存在环路 {exc.args[1]}") from exc
        return self

    def validate_for(self, robot_ids: set[str]) -> None:
        unknown = {node.robot_id for node in self.tasks} - robot_ids
        if unknown:
            raise ValueError(f"任务引用未知机器人 {sorted(unknown)}")


class Planner:
    """One OpenAI-compatible chat request per instruction."""

    def __init__(self, base_url: str, model: str, api_key: str, timeout: float = 90,
                 json_mode: bool = False, *, options: ModelOptions = ModelOptions(),
                 transport: httpx.AsyncBaseTransport | None = None):
        url = urlsplit(base_url)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or url.path.rstrip("/").endswith("/chat/completions")):
            raise ValueError("中心模型需要 HTTP(S) API 根地址，不含凭据或 /chat/completions")
        if not model.strip() or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("中心模型名称不能为空，超时必须为正数")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model, self.timeout, self.json_mode = model, timeout, json_mode
        self.options = options
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.transport = transport

    async def generate(self, instruction: str, context: dict,
                       record: Callable[[str, dict], None]) -> Plan:
        if not instruction.strip():
            raise ValueError("任务不能为空")
        prompt = Path(__file__).with_name("prompts").joinpath("fleet.md").read_text(encoding="utf-8")
        content = json.dumps({**context, "instruction": instruction}, ensure_ascii=False, allow_nan=False)
        payload = {"model": self.model, "stream": False, "messages": [
            {"role": "system", "content": prompt}, {"role": "user", "content": content}]}
        payload.update(self.options.chat_fields(self.model))
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        record("prompt", payload)
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport,
                                         trust_env=self.options.trust_env) as client:
                response = await client.post(self.url, headers=self.headers, json=payload)
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            record("model_response", {"status_code": exc.response.status_code})
            raise ValueError(f"中心模型请求失败 HTTP {exc.response.status_code}") from None
        except httpx.HTTPError as exc:
            record("model_response", {"error": type(exc).__name__})
            raise ValueError(f"中心模型请求失败 {type(exc).__name__}") from None
        try:
            reply = response.json()
            if not isinstance(reply, dict):
                raise ValueError
        except ValueError:
            record("model_response", {"error": "invalid_response", "status_code": response.status_code})
            raise ValueError("中心模型响应不是 JSON 对象") from None
        record("model_response", reply)
        try:
            choice = reply["choices"][0]
            output = choice["message"]["content"]
            if choice["finish_reason"] != "stop" or not isinstance(output, str):
                raise ValueError
            data = json.loads(output)
        except (KeyError, IndexError, TypeError, ValueError):
            raise ValueError("中心模型未返回完整的 JSON 计划") from None
        if isinstance(data, dict) and data.get("tasks") == [] and isinstance(data.get("reason"), str):
            raise ValueError(f"无法规划：{data['reason'][:1024]}")
        plan = Plan.model_validate(data)
        plan.validate_for({robot["id"] for robot in context["robots"]})
        return plan
