import contextlib
import io
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx

from behavior_runtime.__main__ import configure_http_hosts, parse


class LanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("behavior_runtime.__main__.read_env", return_value={}))

    def test_bind_host_is_a_single_address_or_name(self):
        self.assertEqual(parse(["serve"]).host, "127.0.0.1")
        for host in ("0.0.0.0", "10.1.2.3", "127.0.0.1", "localhost", "sim.test", "::1"):
            with self.subTest(host=host):
                self.assertEqual(parse(["serve", "--host", host]).host, host)
        for host in ("", "10.1.2.3/24", "http://localhost", "0.0.0.0:18080", "10.1.2.999"):
            with self.subTest(host=host), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse(["serve", "--host", host])

    async def test_clients_from_other_subnets_can_use_console_and_api(self):
        app = FastAPI()
        configure_http_hosts(app, parse(["serve", "--host", "0.0.0.0"]).host)

        @app.get("/")
        async def home():
            return {"ok": True}

        @app.post("/tasks")
        async def submit():
            return {"accepted": True}

        for client, destination, host, status in [
                ("127.0.0.1", "127.0.0.1", "localhost", 200),
                ("10.1.2.4", "10.1.2.3", "10.1.2.3", 200),
                ("10.1.3.2", "10.1.2.3", "10.1.2.3", 200),
                ("192.168.1.5", "192.168.1.2", "192.168.1.2", 200),
                ("10.1.2.4", "10.1.2.3", "example.test", 400)]:
            with self.subTest(client=client, destination=destination, host=host):
                transport = httpx.ASGITransport(app=app, client=(client, 10000))
                async with httpx.AsyncClient(transport=transport, base_url=f"http://{destination}:18080",
                                             headers={"Host": f"{host}:18080"}) as c:
                    self.assertEqual((await c.get("/")).status_code, status)
                    self.assertEqual((await c.post("/tasks")).status_code, status)
