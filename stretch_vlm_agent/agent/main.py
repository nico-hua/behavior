"""Configuration and entry point for the standalone Stretch VLM agent."""
import argparse
import contextlib
from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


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
    robot_url: str = "http://127.0.0.1:18765"
    max_steps: int = 24
    task_timeout: int = 600
    runs_dir: Path = ROOT / "records" / "tasks"

    @property
    def configured(self):
        return bool(self.base_url and self.model and self.api_key)

    @classmethod
    def load(cls):
        values = read_env(ROOT / ".env")
        url = values.get("VLM_BASE_URL", "").strip()
        return cls(base_url=endpoint(url, "VLM_BASE_URL") if url else "",
                   model=values.get("VLM_MODEL", "qwen4-max").strip(),
                   api_key=values.get("VLM_API_KEY", "").strip(),
                   robot_url=endpoint(values.get("ROBOT_BASE_URL", "http://127.0.0.1:18765"), "ROBOT_BASE_URL"),
                   max_steps=integer(values, "AGENT_MAX_STEPS", 24, 1, 200),
                   task_timeout=integer(values, "AGENT_TASK_TIMEOUT", 600, 1, 7200),
                   runs_dir=Path(values.get("AGENT_RUNS_DIR", str(ROOT / "records" / "tasks"))).resolve())


def main():
    from api.agent_socket import AGENT_SOCKET, create_agent_socket_server

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print-port", action="store_true", help="print the public HTTP port")
    if parser.parse_args().print_port:
        print(18765)
        return
    config = AgentConfig.load()
    config.runs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with create_agent_socket_server(config) as server:
        print(f"Stretch Agent ready on {AGENT_SOCKET}", flush=True)
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()


if __name__ == "__main__":
    main()
