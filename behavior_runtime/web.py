"""Serve only the console assets and the active simulator's last overview frame."""
import asyncio
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import ROOT


WEB_ROOT = ROOT / "web"


async def require_same_origin(request: Request):
    """Block cross-origin browser writes while preserving clients such as curl."""
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origins = request.headers.getlist("origin")
    if origins and origins != [f"{request.url.scheme}://{request.url.netloc}"]:
        raise HTTPException(403, "请通过同一地址访问控制台和 API")


def _read_overview(path: Path) -> bytes:
    # The simulator atomically replaces this file. Read one inode so the
    # Content-Length and response bytes always describe the same frame.
    try:
        if path.resolve(strict=True) == path and path.is_file():
            return path.read_bytes()
    except (OSError, RuntimeError):
        pass
    raise HTTPException(404, "当前会话暂无全景图", headers={"Cache-Control": "no-store"})


def install_console(app, records, state):
    sessions = Path(records).resolve() / "sessions"
    app.mount("/static", StaticFiles(directory=WEB_ROOT), name="static")

    @app.get("/", include_in_schema=False)
    async def console():
        return FileResponse(WEB_ROOT / "index.html", media_type="text/html", headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "script-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        })

    @app.get("/scene/overview.jpg", response_class=Response,
             responses={200: {"content": {"image/jpeg": {}}}})
    async def overview():
        """当前仿真会话的第三人称快照。未生成图片时返回 404。"""
        # Runtime.snapshot validates the session identifier and scene identity.
        current = await state()
        path = sessions / current["session"] / "overview.jpg"
        frame = await asyncio.to_thread(_read_overview, path)
        return Response(frame, media_type="image/jpeg", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })
