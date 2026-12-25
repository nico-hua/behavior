import contextlib
import io
import unittest

from fastapi import FastAPI
import httpx

from behavior_runtime.__main__ import parse, restrict_lan


class LanTests(unittest.IsolatedAsyncioTestCase):
    def test_explicit_private_interface(self):
        self.assertIsNone(parse(["serve"]).lan)
        for options in (["--lan", "10.1.2.3"], ["--lan", "0.0.0.0/0"],
                        ["--lan", "10.1.2.3/24", "--host", "0.0.0.0"],
                        ["--lan", "10.1.2.0/24"], ["--lan", "192.168.1.5/8"]):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse(["serve", *options])

    async def test_private_peer_and_host(self):
        app = FastAPI()
        restrict_lan(app, parse(["serve", "--lan", "10.1.2.3/24"]).lan)

        @app.get("/")
        async def home():
            return {"ok": True}

        for client, host, status in [
                ("127.0.0.1", "localhost", 200), ("10.1.2.4", "10.1.2.3", 200),
                ("10.1.3.2", "10.1.2.3", 403), ("10.1.2.4", "example.test", 400)]:
            with self.subTest(client=client, host=host):
                transport = httpx.ASGITransport(app=app, client=(client, 10000))
                async with httpx.AsyncClient(transport=transport) as c:
                    r = await c.get(f"http://{host}:18080/", headers={"X-Forwarded-For": "127.0.0.1"})
                    self.assertEqual(r.status_code, status)
