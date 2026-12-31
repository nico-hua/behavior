"""Shared request settings and safe timing events for the two model clients."""
from dataclasses import dataclass
import time
from uuid import uuid4


@dataclass(frozen=True)
class ModelOptions:
    trust_env: bool = False
    thinking: str = "disabled"
    reasoning_effort: str = "low"

    @classmethod
    def from_values(cls, values, prefix):
        def choice(suffix, default, allowed):
            key = f"{prefix}_{suffix}"
            value = values.get(key, "").strip().lower() or default
            if value not in allowed:
                raise ValueError(f"{key} must be one of {', '.join(allowed)}")
            return value

        return cls(
            trust_env=choice("TRUST_ENV", "false", ("false", "true", "0", "1")) in ("true", "1"),
            thinking=choice("THINKING", cls.thinking, ("auto", "disabled", "enabled")),
            reasoning_effort=choice("REASONING_EFFORT", cls.reasoning_effort, ("low", "high", "max")),
        )

    def chat_fields(self, model):
        """Use provider-specific extensions only for recognized model families."""
        if self.thinking == "auto":
            return {}
        name = model.lower().rsplit("/", 1)[-1]
        if name.startswith("deepseek-"):
            fields = {"thinking": {"type": self.thinking}}
            if self.thinking == "enabled":
                fields["reasoning_effort"] = self.reasoning_effort
            return fields
        if name.startswith("qwen"):
            return {"enable_thinking": self.thinking == "enabled"}
        return {}


def model_result(component, payload, started, reply):
    """Record request latency and numeric token counts, never message content or arbitrary metadata."""
    thinking = payload.get("thinking", {}).get("type", "auto")
    if "enable_thinking" in payload:
        thinking = "enabled" if payload["enable_thinking"] else "disabled"
    reply = reply if isinstance(reply, dict) else {}
    event = {"event": "model_result", "call_id": uuid4().hex, "component": component, "model": payload["model"],
             "thinking": thinking, "duration_ms": round((time.monotonic() - started) * 1000),
             "status": "succeeded" if reply.get("choices") else "failed"}
    usage = reply.get("usage")
    if isinstance(usage, dict):
        for key, source, field in (
            ("prompt_tokens", usage, "prompt_tokens"),
            ("completion_tokens", usage, "completion_tokens"),
            ("total_tokens", usage, "total_tokens"),
            ("reasoning_tokens", usage.get("completion_tokens_details"), "reasoning_tokens"),
            ("cache_hit_tokens", usage.get("prompt_tokens_details"), "cached_tokens"),
            ("cache_hit_tokens", usage, "prompt_cache_hit_tokens"),
        ):
            if isinstance(source, dict) and type(source.get(field)) is int and source[field] >= 0:
                event[key] = source[field]
        if "total_tokens" not in event and "prompt_tokens" in event and "completion_tokens" in event:
            event["total_tokens"] = event["prompt_tokens"] + event["completion_tokens"]
    return event
