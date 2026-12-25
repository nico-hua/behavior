"""VLM configuration shared by all robot workers."""
from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlsplit

from model_options import ModelOptions

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = ROOT / ".env"


def read_env(path):
    values = {}
    if path.is_file():
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not key.strip().isidentifier():
                raise ValueError(f"Invalid assignment in .env line {number}")
            value = value.strip()
            if value[:1] in {"'", '"'}:
                if len(value) < 2 or value[-1] != value[0]:
                    raise ValueError(f"Unterminated quote in .env line {number}")
                value = value[1:-1]
            values[key.strip()] = value
    return {**values, **os.environ}


def endpoint(value, key):
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment or any(c in value for c in " {}<>\r\n")):
        raise ValueError(f"{key} must be a concrete HTTP(S) base URL")
    return value.rstrip("/")


def integer(values, key, default, lower, upper):
    value = int(values.get(key, default))
    if not lower <= value <= upper:
        raise ValueError(f"{key} must be between {lower} and {upper}")
    return value


@dataclass(frozen=True)
class AgentConfig:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    max_steps: int = 24
    task_timeout: int = 600
    options: ModelOptions = field(default_factory=ModelOptions)

    @property
    def configured(self):
        return bool(self.base_url and self.model and self.api_key)

    @classmethod
    def load(cls, env_file=None):
        """Read robot settings from the project .env, with process variables taking priority."""
        return cls.from_values(read_env(DEFAULT_ENV_FILE if env_file is None else Path(env_file)))

    @classmethod
    def from_values(cls, values):
        """Use only VLM and agent settings from a shared configuration snapshot."""
        url = values.get("VLM_BASE_URL", "").strip()
        return cls(base_url=endpoint(url, "VLM_BASE_URL") if url else "",
                   model=values.get("VLM_MODEL", "qwen4-max").strip(),
                   api_key=values.get("VLM_API_KEY", "").strip(),
                   max_steps=integer(values, "AGENT_MAX_STEPS", 24, 1, 200),
                   task_timeout=integer(values, "AGENT_TASK_TIMEOUT", 600, 1, 7200),
                   options=ModelOptions.from_values(values, "VLM"))
