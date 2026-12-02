"""Serial, multimodal tool-calling loop for the Stretch HTTP service."""
import base64
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from agent.prompt import SYSTEM
from agent.tools import TOOLS, parse_tool_call


class ModelError(RuntimeError):
    pass


class IncompleteReply(ModelError):
    def __init__(self, reason, message):
        super().__init__("VLM 未返回完整决策，finish_reason=" + str(reason)[:60])
        self.message = message


class ArchiveError(RuntimeError):
    pass


def _record_message(archive, message, step, *, images=None):
    if archive is not None:
        try:
            archive.append(message, step, images=images)
        except Exception as exc:
            raise ArchiveError("message_archive_write_failed") from exc


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _chat(config, messages, timeout):
    """Use a single request per decision. Transport failures never replay a robot tool."""
    payload = {"model": config.model, "messages": messages, "tools": TOOLS, "stream": False}
    req = Request(config.base_url.rstrip("/") + "/chat/completions",
                  data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                  headers={"Authorization": "Bearer " + config.api_key, "Content-Type": "application/json"})
    try:
        with build_opener(_NoRedirects()).open(req, timeout=timeout) as response:
            reply = json.load(response)
    except HTTPError as exc:
        exc.close()
        hint = {400: "检查模型的图像、工具与消息格式支持", 401: "检查 API key 和地域",
                403: "检查模型授权、API key 和地域", 404: "检查基础地址与模型名",
                429: "检查模型限流或额度"}.get(exc.code, "检查模型服务状态")
        raise ModelError(f"VLM HTTP {exc.code}，{hint}") from None
    except (TimeoutError, URLError, OSError) as exc:
        raise ModelError(f"VLM 连接失败（{type(exc).__name__}）") from None
    except (ValueError, UnicodeError):
        raise ModelError("VLM 响应不是有效 JSON") from None
    try:
        choice = reply["choices"][0]
        reason = choice.get("finish_reason")
        msg = choice["message"]
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            raise ModelError("VLM 未返回 assistant 消息")
        # In Qwen thinking mode the assistant reasoning field may be required on the next turn.
        message = {k: msg[k] for k in ("role", "content", "tool_calls", "reasoning_content") if k in msg}
        if reason not in ("tool_calls", "stop", None) or (reason == "tool_calls" and not message.get("tool_calls")):
            raise IncompleteReply(reason, message)
        return message
    except (IndexError, KeyError, TypeError, AttributeError):
        raise ModelError("VLM 响应缺少有效的 choices/message 字段") from None


def _observation(messages, robot, after, step, emit, archive):
    obs = robot.observe(after=after)
    session = obs.get("session")
    tag = f"observation:{step + 1}"
    blocks = [{"type": "text", "text": f"机器人传感器反馈 | {tag} | session={session}"}]
    images = {}
    event = {"event": "observation", "step": step, "session": session, "errors": obs.get("errors") or {}}
    for name, label in (("head", "HEAD｜头部摄像头：云台上的工作区视角"),
                        ("wrist", "WRIST｜腕部摄像头：夹爪附近的视角")):
        frame = obs.get(name)
        if frame is None:
            event[name] = None
            blocks.append({"type": "text", "text": f"{label} | unavailable"})
            continue
        metadata = {k: frame[k] for k in ("sample_id", "captured_at")}
        event[name] = metadata
        blocks.append({"type": "text", "text": f"{label} | sample_id={metadata['sample_id']} | captured_at={metadata['captured_at']}"})
        encoded = base64.b64encode(frame["data"]).decode("ascii")
        images[len(blocks)] = (name, frame["data"])
        blocks.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}})
    observation = {"role": "user", "content": blocks}
    _record_message(archive, observation, step, images=images)
    # Retain metadata for older observations, with only the two latest visual pairs at full resolution.
    old = [m for m in messages if isinstance(m.get("content"), list)
           and any(b.get("type") == "image_url" for b in m["content"])]
    for msg in old[:-1]:
        msg["content"] = [b if b.get("type") != "image_url" else {"type":"text","text":"（较早采样，图像已归档为元数据）"}
                          for b in msg["content"]]
    messages.append(observation)
    emit(event)
    return session, bool(images)


def _final(message):
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            part["text"] for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        )
    if isinstance(content, str) and content.strip():
        return {"status": "succeeded", "answer": content}
    return {"status": "incomplete", "answer": "模型结束了本轮，但没有返回答复。",
            "error": "empty_final_response"}


def run_task(config, robot, instruction, emit, archive=None):
    """Run one user task with serial tools and fresh dual-camera feedback."""
    deadline = time.monotonic() + config.task_timeout
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": instruction}]
    def timed_out():
        return {"status": "incomplete", "answer": "任务已到达时间上限。", "error": "task_timeout"}

    try:
        for message in messages:
            _record_message(archive, message, 0)
        if hasattr(robot, "set_deadline"):
            robot.set_deadline(deadline)
        session, has_images = _observation(messages, robot, None, 0, emit, archive)
        if not session:
            return {"status": "failed", "answer": "机器人会话尚未就绪。", "error": "robot_unavailable"}
        if not has_images:
            return {"status": "incomplete", "answer": "两路摄像头都没有返回首帧，无法依据现场画面执行任务。",
                    "error": "initial_images_unavailable"}
        seen_ids = set()
        for step in range(1, config.max_steps + 2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return timed_out()
            emit({"event": "model_call", "step": step})
            try:
                msg = _chat(config, messages, remaining)
            except IncompleteReply as exc:
                _record_message(archive, exc.message, step)
                raise
            _record_message(archive, msg, step)
            if time.monotonic() >= deadline:
                return timed_out()
            calls = msg.get("tool_calls")
            if calls is None or calls == []:
                return _final(msg)
            if not isinstance(calls, list):
                raise ModelError("VLM 返回了无效工具调用")
            if step > config.max_steps:
                return {"status":"incomplete", "answer":"任务已到达最大工具轮数。", "error":"max_steps"}
            if time.monotonic() >= deadline:
                return timed_out()
            for call in calls:
                uid = call.get("id") if isinstance(call, dict) else None
                if (not isinstance(uid, str) or not uid or uid in seen_ids or
                        not isinstance(call.get("function"), dict) or not isinstance(call["function"].get("name"), str)):
                    raise ModelError("VLM 返回了重复 ID 或不完整的工具调用")
                seen_ids.add(uid)
            messages.append(msg)
            ended_at = None
            for call in calls:
                name = call["function"]["name"]
                try:
                    if len(calls) != 1:
                        raise ValueError("一次只能提交一个工具调用。本轮所有操作均未执行，请重新选择一个。")
                    name, args = parse_tool_call(call)
                except ValueError as exc:
                    result = {"status":"failed", "error":str(exc)}
                else:
                    emit({"event":"tool_call", "step":step, "tool":name, "arguments":args})
                    if name == "observe":
                        result = {"status":"succeeded", "observation_follows":True}
                    else:
                        result = robot.run_tool(name, args)
                status = result.get("status")
                uid = result.get("action_id")
                ended_at = result.get("ended_at")
                note = {"event": "tool_result", "step":step, "tool":name, "status":status}
                if uid:
                    note["action_id"] = uid
                if result.get("error"):
                    note["error"] = result["error"]
                tool_message = {"role": "tool", "tool_call_id": call["id"],
                                "content": json.dumps(result, ensure_ascii=False, allow_nan=False)}
                emit(note)
                _record_message(archive, tool_message, step)
                if status in ("unknown", "indeterminate"):
                    return {"status":"incomplete", "answer":"机器人动作结果尚未确认，已停止后续操作。",
                            "error":"unknown_action_result", "action_id":uid}
                messages.append(tool_message)
            if time.monotonic() >= deadline:
                return timed_out()
            current_session, _ = _observation(messages, robot, ended_at, step, emit, archive)
            if current_session != session:
                return {"status":"incomplete", "answer":"机器人会话发生变化，已停止当前任务。", "error":"session_changed"}
    except ArchiveError:
        return {"status": "failed", "answer": "消息轨迹写入失败，任务已停止。", "error": "message_archive_write_failed"}
    except ModelError as exc:
        return {"status":"failed", "answer":str(exc), "error":str(exc)}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        return {"status":"failed", "answer":"机器人数据读取或任务处理失败。", "error":type(exc).__name__}
