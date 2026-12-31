"""Generate one robot-assigned task graph from the current scene and instruction."""
from collections.abc import Callable
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx

from model_options import ModelOptions
from .models import Plan


SYSTEM_PROMPT = Path(__file__).with_name("prompts") / "system.md"


def object_reference_warnings(plan: Plan, objects) -> list[str]:
    """Report literal references for the archive without changing or rejecting a plan."""
    by_name = {}
    known = set()
    for obj in objects:
        known.add(obj["id"])
        if obj.get("name"):
            by_name.setdefault(obj["name"], set()).add(obj["id"])
    if not by_name:
        return []
    warnings = []

    # Prefer the longest matching name when two scene labels share a prefix.
    names = "|".join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    reference = r"[(（]\s*(?P<id>[a-zA-Z_0-9][a-zA-Z_0-9.-]*)\s*[)）]"
    # Consume a parenthesized ID as a unit, including for English object labels.
    tokens = re.compile(rf"{reference}|(?P<name>{names})|(?P<word>[A-Za-z_0-9][A-Za-z_0-9.-]*)")
    for node in plan.tasks:
        text = node.description
        for token in tokens.finditer(text):
            if token["id"] is not None and token["id"] not in known:
                warnings.append(f"{node.id} 引用未知物体 ID {token['id']}")
            if token["word"] and token["word"].rstrip(".") in known:
                warnings.append(f"{node.id} 中的物体 ID {token['word']} 缺少名称标注")
            if name := token["name"]:
                ref = tokens.match(text, token.end())
                actual = ref["id"] if ref else None
                if actual is None:
                    warnings.append(f"{node.id} 中的「{name}」未标注物体 ID")
                elif actual in known and actual not in by_name[name]:
                    warnings.append(f"{node.id} 中的「{name}」与物体 ID {actual} 不匹配")
    return list(dict.fromkeys(warnings))


class Planner:
    """One OpenAI-compatible chat request per proposal."""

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
        prompt = SYSTEM_PROMPT.read_text(encoding="utf-8")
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
