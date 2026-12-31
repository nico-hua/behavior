"""Serial, multimodal tool calling for robot assignments."""
import base64
import json
import time

from model_options import model_result
from .model_transport import ModelError, post_chat
from .plugin import CLIENT_TOOLS

_UNCERTAIN = ("unknown", "indeterminate")
_IMAGE_PLACEHOLDER = "（较早采样，图像已归档为元数据）"


class IncompleteReply(ModelError):
    def __init__(self, reason, message):
        super().__init__("VLM 未返回完整决策，finish_reason=" + str(reason)[:60])
        self.message = message


class ArchiveError(RuntimeError):
    pass


class _TaskCancelled(Exception):
    pass


class _TaskTimeout(Exception):
    pass


def _record_message(archive, message, step, *, images=None):
    if archive is not None:
        try:
            archive.append(message, step, images=images)
        except Exception as exc:
            raise ArchiveError("message_archive_write_failed") from exc


def _chat(config, messages, timeout, cancel_requested, *, tools, emit=None, step=None, archive=None):
    """Use a single request per decision. Transport failures never replay a robot tool."""
    payload = {"model": config.model, "messages": messages, "tools": tools, "stream": False}
    payload.update(config.options.chat_fields(config.model))
    if hasattr(archive, "record_request"):
        try:
            archive.record_request(payload, step, _IMAGE_PLACEHOLDER)
        except Exception as exc:
            raise ArchiveError("message_archive_write_failed") from exc
    started = time.monotonic()
    reply = None
    try:
        reply = post_chat(config.base_url.rstrip("/") + "/chat/completions", payload,
                          config.api_key, timeout, cancel_requested, trust_env=config.options.trust_env)
    finally:
        if emit is not None:
            emit({**model_result("agent", payload, started, reply), "step": step})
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
    event = {"event": "observation", "step": step, "session": session,
             "evidence_ref": tag, "errors": obs.get("errors") or {}}
    for name in robot.cameras:
        label = name.upper()
        frame = obs.get(name)
        if frame is None:
            event[name] = None
            blocks.append({"type": "text", "text": f"{label} | unavailable"})
            continue
        metadata = {k: frame[k] for k in ("sample_id", "captured_at")}
        event[name] = metadata
        detail = f"{label} | sample_id={metadata['sample_id']} | captured_at={metadata['captured_at']}"
        blocks.append({"type": "text", "text": detail})
        encoded = base64.b64encode(frame["data"]).decode("ascii")
        images[len(blocks)] = (name, frame["data"])
        blocks.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}})
    observation = {"role": "user", "content": blocks}
    _record_message(archive, observation, step, images=images)
    # Keep only the two latest visual observations at full resolution.
    old = [m for m in messages if isinstance(m.get("content"), list)
           and any(b.get("type") == "image_url" for b in m["content"])]
    for msg in old[:-1]:
        msg["content"] = [
            b if b.get("type") != "image_url" else {"type": "text", "text": _IMAGE_PLACEHOLDER}
            for b in msg["content"]
        ]
    messages.append(observation)
    emit(event)
    return session, bool(images)


def _validate_calls(calls, seen_ids):
    """Reject duplicates before executing any part of a model decision."""
    for call in calls:
        uid = call.get("id") if isinstance(call, dict) else None
        if (not isinstance(uid, str) or not uid.strip() or uid in seen_ids or
                call.get("type", "function") != "function" or
                not isinstance(call.get("function"), dict) or not isinstance(call["function"].get("name"), str)):
            raise ModelError("VLM 返回了重复 ID 或不完整的工具调用")
        seen_ids.add(uid)


class _Run:
    """State private to a single dispatch, never shared between workers."""

    def __init__(self, config, robot, instruction, emit, archive, assignment):
        self.config = config
        self.robot = robot
        self.emit = emit
        self.archive = archive
        self.assignment = assignment
        self.deadline = time.monotonic() + config.task_timeout
        self.cancel_requested = getattr(robot, "cancel_requested", lambda: False)
        self.messages = [{"role": "system", "content": assignment.system},
                         {"role": "user", "content": instruction}]
        # A transport or archive exception must never release a robot that
        # might still be executing the last command.
        self.execution_uncertain = False
        self.evidence = set()
        self.confirmed = []
        self.pending_recovery = False
        self.recoveries = 0
        self.exhausted = False

    def _check_cancelled(self):
        if self.cancel_requested():
            raise _TaskCancelled()

    def _remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _TaskTimeout()
        return remaining

    def _decision(self, step, report_only):
        remaining = self._remaining()
        self.emit({"event": "model_call", "step": step})
        self._check_cancelled()
        tools = [self.assignment.report_tool] if report_only else self.assignment.tools
        try:
            msg = _chat(self.config, self.messages, remaining, self.cancel_requested, tools=tools,
                        emit=self.emit, step=step, archive=self.archive)
        except IncompleteReply as exc:
            _record_message(self.archive, exc.message, step)
            raise
        except ModelError:
            self._check_cancelled()
            raise
        _record_message(self.archive, msg, step)
        self._check_cancelled()
        self._remaining()
        return msg

    def _accept_report(self, calls, step):
        if len(calls) != 1:
            return {"status": "failed", "error": "report_must_be_single_call"}
        try:
            name, report = self.assignment.parse(calls[0])
        except ValueError as exc:
            return {"status": "failed", "error": f"invalid_report: {exc}"}
        if set(report["evidence_refs"]) - self.evidence:
            return {"status": "failed", "error": "invalid_report: unknown evidence_refs"}
        if report["success"] and not report["evidence_refs"]:
            # Old boolean-only reporters have no references. Attach an actual local observation.
            report["evidence_refs"] = self.confirmed[-1:]
        if report["success"] and not set(report["evidence_refs"]).intersection(self.confirmed):
            return {"status": "unconfirmed", "error": "missing_success_evidence"}
        if self.exhausted and report["success"]:
            return {"status": "failed", "error": "local_recovery_exhausted"}
        if report["success"] and not self.robot.confirm_session(self.assignment.session):
            self._check_cancelled()
            self._remaining()
            return {"status": "failed", "error": "session_changed_or_unavailable"}
        self._check_cancelled()
        _record_message(self.archive, {"role": "tool", "tool_call_id": calls[0]["id"],
                                       "content": '{"accepted":true}'}, step)
        self.emit({"event": "task_report", "step": step, "tool": name, "arguments": report})
        return {"status": report["status"], "report": report}

    def _tool(self, call, step, *, single):
        name = call["function"]["name"]
        try:
            if not single:
                raise ValueError("一次只能提交一个工具调用。本轮所有操作均未执行，请重新选择一个。")
            name, args = self.assignment.parse(call)
        except ValueError as exc:
            result = {"status": "failed", "error": str(exc)}
        else:
            self.emit({"event": "tool_call", "step": step, "tool": name, "arguments": args})
            self._check_cancelled()
            if name == "observe":
                result = {"status": "succeeded", "observation_follows": True}
            else:
                self.execution_uncertain = name not in CLIENT_TOOLS
                result = self.robot.run_tool(name, args)

        status = result.get("status")
        self.execution_uncertain = status in _UNCERTAIN
        ref = f"tool:{step}"
        if single:
            self.evidence.add(ref)
            result = dict(result, evidence_ref=ref)
        note = {"event": "tool_result", "step": step, "tool": name, "status": status}
        if single:
            note["evidence_ref"] = ref
            if status == "succeeded":
                # observe only schedules a camera read; the frame is verified below.
                if name != "observe":
                    self.confirmed.append(ref)
                if "feedback" in result:
                    note["feedback"] = result["feedback"]
        for key in ("action_id", "error"):
            if result.get(key):
                note[key] = result[key]
        message = {"role": "tool", "tool_call_id": call["id"],
                   "content": json.dumps(result, ensure_ascii=False, allow_nan=False)}
        self.emit(note)
        _record_message(self.archive, message, step)
        self.messages.append(message)
        return result

    def _recover(self, step):
        """After a confirmed failure the model may choose a new action. Never replay commands here."""
        limit = self.assignment.max_local_retries
        self.exhausted = self.recoveries >= limit or step >= self.config.max_steps
        if self.exhausted:
            note = {"role": "user", "content": "本节点已达到局部恢复次数上限，仅可上报失败或无法确认。"}
            _record_message(self.archive, note, step)
            self.messages.append(note)
            self.emit({"event": "local_recovery_exhausted", "step": step,
                       "retries_used": self.recoveries, "max_local_retries": limit})
        else:
            self.pending_recovery = True

    def run(self):
        for message in self.messages:
            _record_message(self.archive, message, 0)
        if hasattr(self.robot, "set_deadline"):
            self.robot.set_deadline(self.deadline)
        self._check_cancelled()
        session, has_images = _observation(self.messages, self.robot, None, 0, self.emit, self.archive)
        self._check_cancelled()
        if not session:
            return {"status": "failed", "answer": "机器人会话尚未就绪。", "error": "robot_unavailable"}
        if self.assignment.session != session:
            return {"status": "failed", "error": "session_changed"}
        if not has_images:
            return {"status": "incomplete", "answer": "摄像头未返回首帧，无法依据现场画面执行任务。",
                    "error": "initial_images_unavailable"}

        self.evidence.add("observation:1")
        self.confirmed.append("observation:1")
        seen_ids = set()
        report_only = False
        for step in range(1, self.config.max_steps + 2):
            # Reserve one last decision to report, even after the final action.
            report_only = report_only or step > self.config.max_steps
            msg = self._decision(step, report_only)
            calls = msg.get("tool_calls")
            if calls is None or calls == []:
                if report_only:
                    return {"status": "failed", "error": "missing_report"}
                # Text cannot complete a fleet task. Allow one report with no more actions.
                reminder = {"role": "user", "content": f"请立即调用 {self.assignment.report_name} 上报结果。"}
                _record_message(self.archive, reminder, step)
                self.messages.extend((msg, reminder))
                report_only = True
                continue
            if not isinstance(calls, list):
                raise ModelError("VLM 返回了无效工具调用")
            self._remaining()
            _validate_calls(calls, seen_ids)
            if any(c["function"]["name"] == self.assignment.report_name for c in calls):
                return self._accept_report(calls, step)
            if report_only:
                return {"status": "failed", "error": "missing_report"}

            if self.pending_recovery:
                self.recoveries += 1
                self.pending_recovery = False
                self.emit({"event": "local_recovery", "step": step, "retries_used": self.recoveries,
                           "max_local_retries": self.assignment.max_local_retries})
            self.messages.append(msg)
            ended_at = None
            failed = False
            for call in calls:
                result = self._tool(call, step, single=len(calls) == 1)
                ended_at = result.get("ended_at")
                failed |= result.get("status") in ("failed", "timed_out")
                if result.get("status") in _UNCERTAIN:
                    return {"status": "incomplete", "answer": "机器人动作结果尚未确认，已停止后续操作。",
                            "error": "unknown_action_result", "action_id": result.get("action_id")}
                if result.get("status") == "cancelled":
                    # An operator can also cancel just this action via the simulator.
                    raise _TaskCancelled()
            self._check_cancelled()
            self._remaining()
            current_session, has_images = _observation(
                self.messages, self.robot, ended_at, step, self.emit, self.archive)
            self._check_cancelled()
            if current_session != session:
                return {"status": "incomplete", "answer": "机器人会话发生变化，已停止当前任务。",
                        "error": "session_changed"}
            if has_images:
                if len(calls) == 1 and result.get("observation_follows"):
                    self.confirmed.append(f"tool:{step}")
                self.evidence.add(f"observation:{step + 1}")
                self.confirmed.append(f"observation:{step + 1}")
            if failed:
                self._recover(step)
                report_only = self.exhausted


def run_task(config, robot, instruction, emit, archive=None, *, assignment):
    """Run one assignment. Only a validated report can close a successful task."""
    task = _Run(config, robot, instruction, emit, archive, assignment)
    result = _guarded_run(task)
    return dict(result, local_retries=task.recoveries)


def _guarded_run(task):
    try:
        return task.run()
    except _TaskCancelled:
        return {"status": "cancelled", "answer": "任务已取消。"}
    except _TaskTimeout:
        return {"status": "incomplete", "answer": "任务已到达时间上限。", "error": "task_timeout"}
    except ArchiveError:
        return {"status": "unknown" if task.execution_uncertain else "failed",
                "answer": "消息轨迹写入失败，任务已停止。", "error": "message_archive_write_failed"}
    except ModelError as exc:
        return {"status": "failed", "answer": str(exc), "error": str(exc)}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        return {"status": "unknown" if task.execution_uncertain else "failed",
                "answer": "机器人数据读取或任务处理失败。", "error": type(exc).__name__}
