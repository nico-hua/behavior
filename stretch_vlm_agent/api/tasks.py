"""Task HTTP handlers shared by the private Agent socket and API tests."""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from agent.tasks import MAX_TASK_BODY, Problem, Tasks
from api.agent_socket import TASK_CANCEL_PATH, TASK_PATH


def _unique(pairs):
    values = {}
    for k, v in pairs:
        if k in values:
            raise ValueError("Duplicate JSON field")
        values[k] = v
    return values


class Handler(BaseHTTPRequestHandler):
    server_version = "StretchAgent/1"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *args):
        pass

    def reply(self, code, data, location=None):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def check_host(self):
        hosts = self.headers.get_all("Host", [])
        try:
            host = urlsplit("//"+hosts[0]).hostname if len(hosts) == 1 else None
        except ValueError:
            host = None
        if host not in ("127.0.0.1", "localhost"):
            raise Problem(403, "Use the loopback endpoint")

    def do_GET(self):
        try:
            self.check_host()
            if self.path == "/health":
                data = self.server.tasks.health()
            elif match := TASK_PATH.fullmatch(self.path):
                data = self.server.tasks.get(match.group(1))
            else:
                raise Problem(404, "Unknown endpoint")
            self.reply(200, data)
        except Problem as exc:
            self.reply(exc.code, {"error": str(exc)})

    def do_POST(self):
        try:
            self.check_host()
            if match := TASK_CANCEL_PATH.fullmatch(self.path):
                if ("Transfer-Encoding" in self.headers or
                        self.headers.get_all("Content-Length", []) not in ([], ["0"])):
                    raise Problem(400, "Cancel requires an empty body")
                task = self.server.tasks.cancel(match.group(1))
                code = 202 if task["status"] == "cancelling" else 200
                self.reply(code, task, "/tasks/" + task["id"])
                return
            if self.path != "/tasks":
                raise Problem(404, "Unknown endpoint")
            if self.headers.get_content_type() != "application/json":
                raise Problem(415, "Send application/json")
            lengths = self.headers.get_all("Content-Length", [])
            if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0])
                    or "Transfer-Encoding" in self.headers):
                raise Problem(400, "Supply one valid Content-Length")
            size = int(lengths[0])
            if size > MAX_TASK_BODY:
                raise Problem(413, "Task body too large")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise Problem(400, "Incomplete body")
            payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            if not isinstance(payload, dict) or set(payload) != {"task"}:
                raise Problem(400, "Send a JSON object containing task")
            instruction = payload["task"]
            if not isinstance(instruction, str) or not instruction.strip():
                raise Problem(400, "task must be a nonempty string")
            if any(0xD800 <= ord(c) <= 0xDFFF for c in instruction):
                raise Problem(400, "task must contain valid Unicode")
            accepted = self.server.tasks.submit(instruction.strip())
            self.reply(202, accepted, "/tasks/"+accepted["id"])
        except Problem as exc:
            self.reply(exc.code, {"error": str(exc)})
        except (ValueError, RecursionError):
            self.reply(400, {"error": "Invalid JSON body"})
        except TimeoutError:
            self.reply(408, {"error": "Request body timed out"})


class TaskServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def server_close(self):
        super().server_close()
        if hasattr(self, "tasks"):
            self.tasks.close()
            del self.tasks


def create_server(config, runner=None, robot_factory=None):
    server = TaskServer(("127.0.0.1", config.port), Handler)
    try:
        server.tasks = Tasks(config, runner, robot_factory)
    except Exception:
        server.server_close()
        raise
    return server
