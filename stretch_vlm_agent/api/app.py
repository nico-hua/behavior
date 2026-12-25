"""Public FastAPI routes for the Stretch simulator and its local VLM Agent."""
import asyncio
import http.client
import json
import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from robot.base_motion import BASE_MOTIONS, base_motion_properties
from robot.props import NAVIGATION_STATIONS
from api.agent_socket import MAX_TASK_BODY, TASK_PATH, request_agent
from api.robot import _ACTION_PATH, _MAX_BODY, _Problem, _request, _unique_fields


def _json_input(schema, *, required=True):
    return {"requestBody": {"required": required, "content": {"application/json": {"schema": schema}}}}


async def _read_body(request, limit, empty_ok=False):
    lengths = request.headers.getlist("content-length")
    if "transfer-encoding" in request.headers:
        raise _Problem(400, "Supply one valid Content-Length")
    media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if not empty_ok and media != "application/json":
        raise _Problem(415, "Send application/json")
    if empty_ok and not lengths:
        return b""
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
        raise _Problem(400, "Supply one valid Content-Length")
    if len(lengths[0]) > 8 or int(lengths[0]) > limit:
        raise _Problem(413, "Request body is too large")
    size = int(lengths[0])
    if empty_ok and size == 0:
        return b""
    if media != "application/json":
        raise _Problem(415, "Send application/json")
    try:
        data = await asyncio.wait_for(request.body(), timeout=5)
    except asyncio.TimeoutError:
        raise _Problem(408, "Request body timed out") from None
    except ClientDisconnect:
        raise _Problem(400, "Incomplete request body") from None
    if len(data) != size:
        raise _Problem(400, "Incomplete request body")
    return data


def _parse(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError) as exc:
        raise _Problem(400, str(exc)) from None


async def _relay(api, method, path, body=None):
    try:
        code, payload, location = await run_in_threadpool(request_agent, api.agent_socket, method, path, body)
    except http.client.HTTPException:
        raise _Problem(502, "Invalid response from the Agent") from None
    except OSError:
        raise _Problem(503, "Agent request could not be confirmed; check the Agent service") from None
    return Response(payload, status_code=code, media_type="application/json",
                    headers={"Location": location} if location else None)


def _get_only(request):
    if ("transfer-encoding" in request.headers or
            request.headers.getlist("content-length") not in ([], ["0"])):
        raise _Problem(400, "GET does not accept a request body")


async def _empty_command(request, operation):
    origins = request.headers.getlist("origin")
    if (origins and origins != ["http://" + request.headers["host"]]) or request.headers.get("sec-fetch-site") == "cross-site":
        raise _Problem(403, f"Cross-origin {operation} is not allowed")
    raw = await _read_body(request, _MAX_BODY, empty_ok=True)
    if raw and _parse(raw) != {}:
        raise _Problem(400, f"{operation.capitalize()} accepts an empty body or an empty JSON object")


def base_app():
    app = FastAPI(title="Stretch Robot & VLM Agent", version="1.0", redirect_slashes=False,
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

    @app.exception_handler(_Problem)
    async def problem(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.code)

    @app.exception_handler(HTTPException)
    async def unknown_route(request, exc):
        if exc.status_code in (404, 405):
            return JSONResponse({"error": "Unknown endpoint"}, status_code=404)
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app


def create_app(api):
    app = base_app()

    @app.get("/health", tags=["Robot"])
    async def robot_health():
        return api._health()

    @app.get("/status", tags=["Robot"])
    async def robot_status():
        return api._status()

    @app.get("/scene/objects", tags=["Robot"])
    async def scene_objects():
        return api._observation("/scene/objects")[0]

    @app.get("/robot/pose", tags=["Robot"])
    async def robot_pose():
        return api._observation("/robot/pose")[0]

    jpeg = {200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}}

    def camera(path):
        data, headers = api._observation(path)
        return Response(data, media_type="image/jpeg", headers=dict(headers))

    @app.get("/cameras/head", tags=["Cameras"], response_class=Response, responses=jpeg)
    async def head_image():
        return camera("/cameras/head")

    @app.get("/cameras/wrist", tags=["Cameras"], response_class=Response, responses=jpeg)
    async def wrist_image():
        return camera("/cameras/wrist")

    @app.get("/actions/{action_id}", tags=["Robot"])
    async def action_status(action_id: str):
        if not _ACTION_PATH.fullmatch("/actions/" + action_id):
            raise _Problem(404, "Unknown endpoint")
        return api._get_action(action_id)

    @app.post("/actions/{action_id}/cancel", tags=["Robot"], status_code=202,
              responses={200: {"description": "Action is cancelled"},
                         404: {"description": "Unknown action"}, 409: {"description": "Action cannot be cancelled"}})
    async def cancel_action(action_id: str, request: Request):
        path = "/actions/" + action_id
        if not _ACTION_PATH.fullmatch(path):
            raise _Problem(404, "Unknown endpoint")
        await _empty_command(request, "cancel")
        row = api._cancel_action(action_id)
        return JSONResponse(row, status_code=202 if row["status"] == "cancelling" else 200,
                            headers={"Location": path})

    @app.post("/actions", tags=["Robot"], status_code=202,
              openapi_extra=_json_input({"type": "object", "required": ["skill"],
                  "properties": {"skill": {"type": "string", "enum": [
                      "look", "look_at_gripper", "navigate", *BASE_MOTIONS, "pick", "place_on", "place_in", "release"]},
                      **base_motion_properties("move_base"), **base_motion_properties("rotate_base")},
                  "if": {"properties": {"skill": {"const": "navigate"}}},
                  "then": {"required": ["target"], "properties": {
                      "target": {"type": "string", "enum": list(NAVIGATION_STATIONS)}}},
                  "else": {"if": {"properties": {"skill": {"const": "look_at_gripper"}}},
                           "then": {"maxProperties": 1}},
                  "example": {"skill": "look", "pan_deg": 0, "tilt_deg": -30}}))
    async def submit_action(request: Request):
        obj = _parse(await _read_body(request, _MAX_BODY))
        try:
            command = _request(obj)
        except ValueError as exc:
            raise _Problem(400, str(exc)) from None
        row = api._submit(command)
        return JSONResponse(row, status_code=202, headers={"Location": "/actions/" + row["id"]})

    @app.post("/reset", tags=["Robot"], status_code=202,
              openapi_extra=_json_input({"type": "object", "maxProperties": 0}, required=False))
    async def reset_scene(request: Request):
        await _empty_command(request, "reset")
        row = api._submit({}, operation="reset")
        return JSONResponse(row, status_code=202, headers={"Location": "/actions/" + row["id"]})

    @app.get("/agent/health", tags=["Agent"])
    async def agent_health(request: Request):
        _get_only(request)
        return await _relay(api, "GET", "/health")

    @app.post("/tasks", tags=["Agent"], status_code=202,
              openapi_extra=_json_input({"type": "object", "required": ["task"], "additionalProperties": False,
                  "properties": {"task": {"type": "string", "example": "看看蓝色桌上有什么。"}}}))
    async def submit_task(request: Request):
        body = await _read_body(request, MAX_TASK_BODY)
        return await _relay(api, "POST", "/tasks", body)

    @app.get("/tasks/{task_id}", tags=["Agent"])
    async def task_status(task_id: str, request: Request):
        path = "/tasks/" + task_id
        if not TASK_PATH.fullmatch(path):
            raise _Problem(404, "Unknown endpoint")
        _get_only(request)
        return await _relay(api, "GET", path)

    @app.post("/tasks/{task_id}/cancel", tags=["Agent"], status_code=202,
              responses={200: {"description": "Task is cancelled"},
                         404: {"description": "Unknown task"}, 409: {"description": "Task already finished"}})
    async def cancel_task(task_id: str, request: Request):
        path = "/tasks/" + task_id
        if not TASK_PATH.fullmatch(path):
            raise _Problem(404, "Unknown endpoint")
        await _empty_command(request, "cancel")
        return await _relay(api, "POST", path + "/cancel")

    return app
