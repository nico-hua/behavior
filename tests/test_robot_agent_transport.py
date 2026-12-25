"""A cancelled model call releases the worker and closes its connection."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
from unittest.mock import patch

from robot_agent.model_transport import ModelError, post_chat


class ModelTransportTests(unittest.TestCase):
    def test_cancel_closes_inflight_request(self):
        received = threading.Event()
        cancelled = threading.Event()
        disconnected = threading.Event()

        class SlowProvider(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                received.set()
                self.connection.settimeout(10)
                if self.rfile.read(1) == b"":
                    disconnected.set()

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), SlowProvider) as server, \
                patch.dict("os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}), \
                ThreadPoolExecutor(1) as pool:
            thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/chat/completions"
                pending = pool.submit(post_chat, url, {"model": "test"}, "test", 20, cancelled.is_set)
                self.assertTrue(received.wait(6))
                cancelled.set()
                with self.assertRaisesRegex(ModelError, "取消"):
                    pending.result(timeout=3)
                self.assertTrue(disconnected.wait(2))
            finally:
                cancelled.set()
                server.shutdown()
                thread.join(2)
