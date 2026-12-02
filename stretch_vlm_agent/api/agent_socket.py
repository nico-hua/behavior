"""Private HTTP connection between the public robot API and the task worker."""
from contextlib import closing
import errno
import http.client
import os
from pathlib import Path
import re
import socket
import socketserver
import stat


AGENT_SOCKET = Path(__file__).resolve().parents[1] / "runtime" / "agent.sock"
TASK_PATH = re.compile(r"/tasks/([0-9a-f]{32})")
TASK_CANCEL_PATH = re.compile(TASK_PATH.pattern + "/cancel")
MAX_TASK_BODY = 32 * 1024


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=8)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.fspath(self.path))


def request_agent(socket_path, method, path, body):
    """Forward only task routes. A POST is made at most once, including on timeout."""
    if not ((method == "GET" and (path == "/health" or TASK_PATH.fullmatch(path))) or
            (method == "POST" and (path == "/tasks" or TASK_CANCEL_PATH.fullmatch(path)))):
        raise ValueError("Unknown Agent route")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    with closing(_UnixConnection(socket_path)) as conn:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        lengths = response.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0])
                or response.headers.get("Transfer-Encoding") is not None
                or response.headers.get_content_type() != "application/json"):
            raise http.client.HTTPException("Invalid Agent response")
        payload = response.read()
        if len(payload) != int(lengths[0]):
            raise http.client.IncompleteRead(payload)
        location = response.getheader("Location")
        if location is not None and not TASK_PATH.fullmatch(location):
            raise http.client.HTTPException("Invalid Agent task location")
        return response.status, payload, location


class _AgentServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    address_family = getattr(socket, "AF_UNIX", None)
    daemon_threads = False
    block_on_close = True

    def server_close(self):
        super().server_close()
        try:
            if getattr(self, "owns_socket", False):
                Path(self.server_address).unlink(missing_ok=True)
                self.owns_socket = False
            if hasattr(self, "tasks"):
                self.tasks.close()
                del self.tasks
        finally:
            if hasattr(self, "socket_lock"):
                self.socket_lock.close()
                del self.socket_lock


def create_agent_socket_server(config, path=AGENT_SOCKET, runner=None, robot_factory=None):
    import fcntl
    from api.tasks import Handler
    from agent.tasks import Tasks

    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    server = _AgentServer(str(path), Handler, bind_and_activate=False)
    try:
        server.socket_lock = path.with_suffix(".sock.lock").open("ab")
        fcntl.flock(server.socket_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # A forced stop can leave our socket on disk. Refuse to replace regular files
        # or a listening socket created by another program.
        if path.exists() or path.is_symlink():
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise FileExistsError(f"Expected a Unix socket at {path}")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise OSError(errno.EADDRINUSE, "Agent socket is already in use")
        server.server_bind()
        server.owns_socket = True
        path.chmod(0o600)
        server.tasks = Tasks(config, runner, robot_factory)
        server.server_activate()
    except BaseException:
        server.server_close()
        raise
    return server
