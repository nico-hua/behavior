"""Request framing, error handling and loopback policy shared by simulation APIs."""
import asyncio
import json
import re

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect


MAX_BODY = 8192
_OBJECT_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON fields are not allowed")
        result[key] = value
    return result


def identifier(value):
    if not isinstance(value, str) or not _OBJECT_ID.fullmatch(value) or ".." in value:
        raise ValueError("Expected a scene object identifier")
    return value


async def read_body(request, limit, empty_ok=False):
    lengths = request.headers.getlist("content-length")
    if "transfer-encoding" in request.headers:
        raise Problem(400, "Supply one valid Content-Length")
    media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if not empty_ok and media != "application/json":
        raise Problem(415, "Send application/json")
    if empty_ok and not lengths:
        return b""
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
        raise Problem(400, "Supply one valid Content-Length")
    if len(lengths[0]) > 8 or int(lengths[0]) > limit:
        raise Problem(413, "Request body is too large")
    size = int(lengths[0])
    if empty_ok and size == 0:
        return b""
    if media != "application/json":
        raise Problem(415, "Send application/json")
    try:
        data = await asyncio.wait_for(request.body(), timeout=5)
    except asyncio.TimeoutError:
        raise Problem(408, "Request body timed out") from None
    except ClientDisconnect:
        raise Problem(400, "Incomplete request body") from None
    if len(data) != size:
        raise Problem(400, "Incomplete request body")
    return data


def parse_json(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError) as exc:
        raise Problem(400, str(exc)) from None


async def empty_command(request, operation):
    origins = request.headers.getlist("origin")
    if (origins and origins != ["http://" + request.headers["host"]]) or request.headers.get("sec-fetch-site") == "cross-site":
        raise Problem(403, f"Cross-origin {operation} is not allowed")
    raw = await read_body(request, MAX_BODY, empty_ok=True)
    if raw and parse_json(raw) != {}:
        raise Problem(400, f"{operation.capitalize()} accepts an empty body or an empty JSON object")


def base_app(title="Behavior simulation"):
    app = FastAPI(title=title, version="1.0", redirect_slashes=False,
                  redoc_url=None, swagger_ui_oauth2_redirect_url=None)

    @app.middleware("http")
    async def loopback_http(request, call_next):
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", hosts[0], re.I):
            reply = JSONResponse({"error": "Use the loopback endpoint"}, status_code=403)
        elif request.url.query:
            reply = JSONResponse({"error": "Unknown endpoint"}, status_code=404)
        else:
            reply = await call_next(request)
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["X-Content-Type-Options"] = "nosniff"
        return reply

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.code)

    @app.exception_handler(HTTPException)
    async def unknown_route(request, exc):
        if exc.status_code in (404, 405):
            return JSONResponse({"error": "Unknown endpoint"}, status_code=404)
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app
