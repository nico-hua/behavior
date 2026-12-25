"""Serial, multimodal tool calling for the standalone and fleet robot services."""
import base64
import json
import time

from agent.model_transport import ModelError, post_chat
from agent.prompt import SYSTEM
from agent.tools import TOOLS, parse_tool_call

_CAMERA_LABELS = {"head": "HEAD｜头部摄像头：云台上的工作区视角",
                  "wrist": "WRIST｜腕部摄像头：夹爪附近的视角"}


class IncompleteReply(ModelError):
    def __init__(self, reason, message):
        super().__init__("VLM 未返回完整决策，finish_reason=" + str(reason)[:60])
        self.message = message


class ArchiveError(RuntimeError):
    pass


class _TaskCancelled(Exception):
    pass


def _record_message(archive, message, step, *, images=None):
    if archive is not None:
        try:
            archive.append(message, step, images=images)
        except Exception as exc:
            raise ArchiveError("message_archive_write_failed") from exc


def _chat(config, messages, timeout, cancel_requested, *, tools=TOOLS):
    """Use a single request per decision. Transport failures never replay a robot tool."""
    payload = {"model": config.model, "messages": messages, "tools": tools, "stream": False}
    reply = post_chat(config.base_url.rstrip("/") + "/chat/completions", payload,
                      config.api_key, timeout, cancel_requested)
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
    for name in getattr(robot, "cameras", _CAMERA_LABELS):
        label = _CAMERA_LABELS.get(name, name.upper())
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
    # Keep only the two latest visual observations at full resolution.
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


def run_task(config, robot, instruction, emit, archive=None, *, assignment=None):
    """Run one user task with serial tools and fresh camera feedback."""
    deadline = time.monotonic() + config.task_timeout
    system = assignment.system if assignment else SYSTEM
    messages = [{"role": "system", "content": system}, {"role": "user", "content": instruction}]
    cancel_requested = getattr(robot, "cancel_requested", lambda: False)
    # A failed archive write or transport exception must never turn an
    # unconfirmed fleet motion into a failure that releases the robot.
    execution_uncertain = False

    def check_cancelled():
        if cancel_requested():
            raise _TaskCancelled()

    def timed_out():
        return {"status": "incomplete", "answer": "任务已到达时间上限。", "error": "task_timeout"}

    try:
        for message in messages:
            _record_message(archive, message, 0)
        if hasattr(robot, "set_deadline"):
            robot.set_deadline(deadline)
        check_cancelled()
        session, has_images = _observation(messages, robot, None, 0, emit, archive)
        check_cancelled()
        if not session:
            return {"status": "failed", "answer": "机器人会话尚未就绪。", "error": "robot_unavailable"}
        if assignment and assignment.session != session:
            return {"status": "failed", "error": "session_changed"}
        if not has_images:
            return {"status": "incomplete", "answer": "摄像头未返回首帧，无法依据现场画面执行任务。",
                    "error": "initial_images_unavailable"}
        seen_ids = set()
        report_only = False
        for step in range(1, config.max_steps + 2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return timed_out()
            emit({"event": "model_call", "step": step})
            check_cancelled()
            options = {}
            if assignment:
                # Reserve the final model decision for reporting even after the
                # last allowed physical operation. Never replay a missing report.
                report_only = report_only or step > config.max_steps
                options["tools"] = [assignment.report_tool] if report_only else assignment.tools
            try:
                msg = _chat(config, messages, remaining, cancel_requested, **options)
            except IncompleteReply as exc:
                _record_message(archive, exc.message, step)
                raise
            except ModelError:
                check_cancelled()
                raise
            _record_message(archive, msg, step)
            check_cancelled()
            if time.monotonic() >= deadline:
                return timed_out()
            calls = msg.get("tool_calls")
            if calls is None or calls == []:
                if not assignment:
                    return _final(msg)
                if report_only:
                    return {"status": "failed", "error": "missing_report"}
                # A text reply has no success semantics in fleet mode. Give the
                # model one chance to encode it, with no more robot tools.
                reminder = {"role": "user", "content": f"请立即调用 {assignment.report_name} 上报结果。"}
                _record_message(archive, reminder, step)
                messages.extend((msg, reminder))
                report_only = True
                continue
            if not isinstance(calls, list):
                raise ModelError("VLM 返回了无效工具调用")
            if not assignment and step > config.max_steps:
                return {"status":"incomplete", "answer":"任务已到达最大工具轮数。", "error":"max_steps"}
            if time.monotonic() >= deadline:
                return timed_out()
            for call in calls:
                uid = call.get("id") if isinstance(call, dict) else None
                if (not isinstance(uid, str) or not uid.strip() or uid in seen_ids or
                        call.get("type", "function") != "function" or
                        not isinstance(call.get("function"), dict) or not isinstance(call["function"].get("name"), str)):
                    raise ModelError("VLM 返回了重复 ID 或不完整的工具调用")
                seen_ids.add(uid)
            if assignment and any(c["function"]["name"] == assignment.report_name for c in calls):
                if len(calls) != 1:
                    return {"status": "failed", "error": "report_must_be_single_call"}
                try:
                    name, report = assignment.parse(calls[0])
                except ValueError as exc:
                    return {"status": "failed", "error": f"invalid_report: {exc}"}
                if report["success"] and not robot.confirm_session(assignment.session):
                    check_cancelled()
                    if time.monotonic() >= deadline:
                        return timed_out()
                    return {"status": "failed", "error": "session_changed_or_unavailable"}
                check_cancelled()
                _record_message(archive, {"role": "tool", "tool_call_id": calls[0]["id"],
                                          "content": '{"accepted":true}'}, step)
                emit({"event": "task_report", "step": step, "tool": name, "arguments": report})
                return {"status": "succeeded" if report["success"] else "failed", "report": report}
            if report_only:
                return {"status": "failed", "error": "missing_report"}
            messages.append(msg)
            ended_at = None
            for call in calls:
                name = call["function"]["name"]
                try:
                    if len(calls) != 1:
                        raise ValueError("一次只能提交一个工具调用。本轮所有操作均未执行，请重新选择一个。")
                    name, args = assignment.parse(call) if assignment else parse_tool_call(call)
                except ValueError as exc:
                    result = {"status":"failed", "error":str(exc)}
                else:
                    emit({"event":"tool_call", "step":step, "tool":name, "arguments":args})
                    check_cancelled()
                    if name == "observe":
                        result = {"status":"succeeded", "observation_follows":True}
                    else:
                        execution_uncertain = assignment is not None and name != "get_robot_pose"
                        result = robot.run_tool(name, args)
                status = result.get("status")
                execution_uncertain = assignment is not None and status in ("unknown", "indeterminate")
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
                if assignment and status == "cancelled":
                    # An operator may cancel just this action via the simulator
                    # API without setting the scheduler's cancellation token.
                    raise _TaskCancelled()
                messages.append(tool_message)
            check_cancelled()
            if time.monotonic() >= deadline:
                return timed_out()
            current_session, _ = _observation(messages, robot, ended_at, step, emit, archive)
            check_cancelled()
            if current_session != session:
                return {"status":"incomplete", "answer":"机器人会话发生变化，已停止当前任务。", "error":"session_changed"}
    except _TaskCancelled:
        return {"status": "cancelled", "answer": "任务已取消。"}
    except ArchiveError:
        return {"status": "unknown" if execution_uncertain else "failed",
                "answer": "消息轨迹写入失败，任务已停止。", "error": "message_archive_write_failed"}
    except ModelError as exc:
        return {"status":"failed", "answer":str(exc), "error":str(exc)}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        return {"status": "unknown" if execution_uncertain else "failed",
                "answer": "机器人数据读取或任务处理失败。", "error": type(exc).__name__}
