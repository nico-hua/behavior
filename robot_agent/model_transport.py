"""One cancellable HTTP request for a VLM decision."""
import asyncio
from contextlib import suppress

import httpx


class ModelError(RuntimeError):
    pass


async def _post(url, payload, api_key, timeout, cancel_requested, *, trust_env):
    deadline = asyncio.get_running_loop().time() + timeout
    if cancel_requested():
        raise ModelError("任务已取消。")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=trust_env) as client:
        request = asyncio.create_task(client.post(
            url, json=payload, headers={"Authorization": "Bearer " + api_key},
        ))
        try:
            while not request.done():
                if cancel_requested():
                    raise ModelError("任务已取消。")
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError("VLM deadline reached")
                await asyncio.wait({request}, timeout=min(remaining, 0.1))
            response = request.result()
        finally:
            if not request.done():
                request.cancel()
                with suppress(asyncio.CancelledError):
                    await request
    response.raise_for_status()
    return response.json()


def post_chat(url, payload, api_key, timeout, cancel_requested, *, trust_env=False):
    """Run in the task worker and close the in-flight connection upon cancellation."""
    try:
        return asyncio.run(_post(url, payload, api_key, timeout, cancel_requested, trust_env=trust_env))
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        hint = {400: "检查模型的图像、工具与消息格式支持", 401: "检查 API key 和地域",
                403: "检查模型授权、API key 和地域", 404: "检查基础地址与模型名",
                429: "检查模型限流或额度"}.get(code, "检查模型服务状态")
        raise ModelError(f"VLM HTTP {code}，{hint}") from None
    except (httpx.RequestError, TimeoutError, OSError) as exc:
        raise ModelError(f"VLM 连接失败（{type(exc).__name__}）") from None
    except (ValueError, UnicodeError):
        raise ModelError("VLM 响应不是有效 JSON") from None
