"""One model call per plan. Only the validated DAG crosses into scheduling."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
import httpx
from openai import APIStatusError, AsyncOpenAI, OpenAIError, omit
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .adapters import Adapter, states as read_states
from .dag import DAG
from .models import Fleet, Plan, RobotState, Scene, Text


class ModelConfig(BaseModel):
    """Independent client settings. Never load or mutate the local agents' environment."""
    model_config = ConfigDict(hide_input_in_errors=True, allow_inf_nan=False)
    base_url: Text
    model: Text
    api_key: SecretStr = SecretStr("")
    timeout: float = Field(default=90, gt=0)
    json_mode: bool = False

    @field_validator("base_url")
    @classmethod
    def check_endpoint(cls, value):
        url = urlsplit(value)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or url.path.rstrip("/").endswith("/chat/completions")):
            raise ValueError("PLANNER_BASE_URL 需要填写 API 根地址，不含凭据或 /chat/completions")
        return value.rstrip("/")

    @classmethod
    def load(cls, path: Path):
        values = {**dotenv_values(path, encoding="utf-8-sig", interpolate=False), **os.environ}
        if not values.get("PLANNER_BASE_URL") or not values.get("PLANNER_MODEL"):
            raise ValueError(f"请在 {path} 或进程环境中设置 PLANNER_BASE_URL 和 PLANNER_MODEL")
        return cls(base_url=values["PLANNER_BASE_URL"], model=values["PLANNER_MODEL"],
                   api_key=values.get("PLANNER_API_KEY") or "",
                   timeout=values.get("PLANNER_TIMEOUT", 90),
                   json_mode=values.get("PLANNER_JSON_MODE", False))


async def observe(fleet: Fleet, agents: dict[str, Adapter]) -> tuple[Scene, dict[str, RobotState]]:
    """Take a fresh snapshot for every user instruction, from either CLI or HTTP."""
    scene = await agents[fleet.scene_source].scene()
    return scene, await read_states(agents)


async def generate(instruction: str, scene: Scene, fleet: Fleet, states: dict[str, RobotState],
                   config: ModelConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> DAG:
    if not instruction.strip():
        raise ValueError("任务不能为空")
    prompt = Path(__file__).with_name("prompts").joinpath("system.md").read_text(encoding="utf-8")
    context = {
        "instruction": instruction,
        "scene": scene.model_dump(exclude_none=True),
        "resources": fleet.resources,
        "models": {k: p.model_dump(exclude={"adapter"}) for k, p in fleet.models.items()},
        "robots": [r.model_dump(include={"id", "model", "description"}) for r in fleet.robots],
        "states": {k: s.model_dump(exclude_none=True) for k, s in states.items()},
    }
    try:
        async with AsyncOpenAI(
            base_url=config.base_url, api_key=config.api_key.get_secret_value(),
            timeout=config.timeout, max_retries=0,
            default_headers={"OpenAI-Organization": omit, "OpenAI-Project": omit},
            http_client=httpx.AsyncClient(transport=transport, trust_env=False),
        ) as sdk:
            reply = await sdk.chat.completions.create(
                model=config.model, stream=False,
                messages=[{"role": "system", "content": prompt},
                          {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
                response_format={"type": "json_object"} if config.json_mode else omit,
            )
        choice = reply.choices[0]
        content = choice.message.content
        if choice.finish_reason != "stop" or not isinstance(content, str):
            raise ValueError("模型未返回完整的 JSON 计划")
    except APIStatusError as exc:
        raise ValueError(f"中心模型请求失败 HTTP {exc.status_code}，请检查模型配置") from None
    except OpenAIError as exc:
        raise ValueError(f"中心模型请求失败 {type(exc).__name__}") from None
    except (AttributeError, IndexError, TypeError) as exc:
        raise ValueError("模型响应缺少 choices/message/content") from exc
    return DAG(Plan.model_validate_json(content), scene, fleet)
