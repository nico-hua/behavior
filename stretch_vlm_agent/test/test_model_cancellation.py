import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from agent.model_transport import ModelError, post_chat


class ModelCancellationTests(unittest.TestCase):
    def test_cancel_closes_slow_provider_request_and_releases_worker(self):
        received = threading.Event()
        cancelled = threading.Event()
        disconnected = threading.Event()
        requests = []

        class SlowProvider(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                received.set()
                self.connection.settimeout(10)
                if self.rfile.read(1) == b"":
                    disconnected.set()

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), SlowProvider) as server:
            endpoint = f"http://127.0.0.1:{server.server_port}/chat/completions"
            errors = []

            def call():
                try:
                    post_chat(endpoint, {"model": "test"}, "test", 20, cancelled.is_set)
                except ModelError as exc:
                    errors.append(str(exc))

            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            with patch.dict("os.environ", {"NO_PROXY": "127.0.0.1"}):
                worker = threading.Thread(target=call, daemon=True)
                worker.start()
                try:
                    self.assertTrue(received.wait(6))
                    cancelled.set()
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(errors, ["任务已取消。"])
                    self.assertTrue(disconnected.wait(2))
                    self.assertEqual(requests, [{"model": "test"}])
                finally:
                    cancelled.set()
                    server.shutdown()
                    thread.join(2)
