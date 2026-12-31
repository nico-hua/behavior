const timeFormat = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

const tools = new Map(Object.entries({
  navigate: "导航", pick: "抓取", place_on: "放到台面", place_in: "投放到容器",
  move_base: "移动底盘", rotate_base: "旋转底盘", retract: "撤回机械臂",
  observe: "观察", look: "调整视角", look_at: "查看目标", release: "松开夹爪",
  look_at_gripper: "观察夹爪", get_gripper_state: "检查夹爪", get_robot_pose: "读取位姿",
}));

const statuses = new Map(Object.entries({
  pending: ["等待", "neutral"], running: ["执行中", "active"], succeeded: ["成功", "ok"],
  planned: ["仅规划", "ok"], failed: ["失败", "bad"], timed_out: ["超时", "bad"],
  skipped: ["跳过", "neutral"], cancelled: ["已取消", "neutral"], interrupted: ["中断", "warn"],
  not_applicable: ["条件不符", "neutral"], unconfirmed: ["证据不足", "warn"], unknown: ["动作未确认", "warn"], indeterminate: ["待确认", "warn"], incomplete: ["未完成", "warn"],
}));

function element(tag, className, text) {
  const el = document.createElement(tag);
  el.className = className;
  if (text != null) el.textContent = typeof text === "object" ? JSON.stringify(text) : text;
  return el;
}

function describe(event, args) {
  const tool = tools.get(event.tool) || event.tool || "工具";
  let [status, tone] = statuses.get(event.status) || [event.status, "neutral"];
  let title = event.event;
  let note = event.failure_reason || event.error;
  switch (event.event) {
    case "planning":
      title = "开始规划任务";
      tone = "active";
      break;
    case "finished":
      title = "任务结束";
      break;
    case "node":
      title = "节点 · " + event.node_id;
      break;
    case "observation":
      title = "采集相机画面";
      if (Object.keys(event.errors || {}).length) {
        note = event.errors;
        [status, tone] = ["异常", "warn"];
      }
      break;
    case "model_call":
      title = "请求模型决策";
      break;
    case "model_result": {
      title = "模型请求 · " + event.model + " · " + (event.duration_ms / 1000).toFixed(2) + " 秒";
      const counts = [["输入", event.prompt_tokens], ["输出", event.completion_tokens],
        ["思考", event.reasoning_tokens], ["缓存命中", event.cache_hit_tokens]]
        .filter(([, count]) => Number.isFinite(count))
        .map(([label, count]) => label + " " + count);
      if (counts.length) note = counts.join(" · ") + " Token";
      break;
    }
    case "tool_call":
    case "tool_result": {
      const target = [args?.object, args?.target].filter(Boolean).join(" → ");
      const motion = args?.distance_m != null ? args.distance_m + " m" :
        args?.angle_deg != null ? args.angle_deg + "°" : "";
      title = [tool, target || motion].filter(Boolean).join(" · ");
      if (event.event === "tool_call") [status, tone] = ["已调用", "active"];
      break;
    }
    case "task_report":
      title = "机器人上报";
      note = args?.failure_reason || args?.summary;
      [status, tone] = statuses.get(args?.status) || (args?.success ? ["成功", "ok"] : ["失败", "bad"]);
      break;
    case "placement_check":
      title = "放置校验";
      [status, tone] = event.success ? ["通过", "ok"] : ["未通过", "bad"];
      break;
  }
  return { title, note, status, tone };
}

function makeRow(event, args, debug) {
  const { title, note, status, tone } = describe(event, args);
  const row = element(debug ? "details" : "div", "ev-row ev-" + tone);
  const line = element(debug ? "summary" : "div", "ev-line");
  const date = new Date(event.at);
  const time = element("time", "ev-time", Number.isFinite(date.getTime()) ? timeFormat.format(date) : "—");
  if (event.at) time.dateTime = event.at;
  const body = element("span", "ev-body");
  body.append(element("span", "ev-robot", event.robot_id || "中心规划器"), document.createTextNode(title));
  if (typeof note === "string" && note.length > 155 && !debug) {
    const more = element("details", "ev-note");
    more.append(element("summary", "", "展开完整内容"), element("span", "", note));
    body.append(more);
  } else if (note) body.append(element("span", "ev-note", note));
  if (debug) {
    const meta = ["#" + event.seq, event.event, event.tool];
    if (event.step != null) meta.push("步骤 " + event.step);
    body.append(element("span", "ev-meta", meta.filter(Boolean).join(" · ")));
    row.addEventListener("toggle", () => {
      row.append(element("pre", "ev-raw", JSON.stringify(event, null, 2)));
    }, { once: true });
  }
  line.append(time, body, element("span", "ev-status", status));
  row.append(line);
  return row;
}

// A worker accepts only one tool call per step. Match its result inside that
// assignment, even when two different robots use the same tool concurrently.
function timeline(events, nodeId, debug) {
  const rows = new Map();
  const calls = new Map();
  const ordered = events.filter(e => nodeId == null || e.node_id === nodeId)
    .sort((a, b) => a.seq - b.seq);
  for (const event of ordered) {
    if (!debug && (event.event === "model_call" || event.event === "model_result" ||
        (event.event === "observation" && !Object.keys(event.errors || {}).length))) continue;
    let args = event.arguments;
    const assignment = event.task_id ?? event.node_id ?? event.robot_id;
    if (event.event === "tool_call") {
      calls.set(assignment, event);
    } else if (event.event === "tool_result") {
      const call = calls.get(assignment);
      if (call && call.step === event.step && call.tool === event.tool) {
        args = call.arguments;
        if (!debug) rows.delete(call.seq);
      }
    }
    rows.set(event.seq, { event, args });
  }
  return rows;
}

const views = new WeakMap();

/** Render the accumulated event pages for one run, newest first. */
export function renderEvents(container, events, { nodeId = null, debug = false } = {}) {
  const run = events[0]?.run_id;
  let view = views.get(container);
  if (!view || view.run !== run || view.nodeId !== nodeId || view.debug !== debug ||
      view.list.parentNode !== container) {
    const list = element("div", "event-timeline");
    list.setAttribute("role", "region");
    list.setAttribute("aria-label", "执行时间线，最新事件在前");
    container.replaceChildren(list);
    view = { list, run, nodeId, debug, rows: new Map() };
    views.set(container, view);
  }
  // Events in the store are immutable and fetched in ascending seq order.
  const last = events.at(-1)?.seq;
  if (view.count === events.length && view.last === last) return;
  view.count = events.length;
  view.last = last;
  const { list, rows } = view;
  const data = timeline(events, nodeId, debug);
  const top = list.scrollTop;
  const height = top ? list.scrollHeight : 0;
  if (!data.size) {
    rows.clear();
    list.replaceChildren(element("div", "ev-empty", nodeId == null ? "暂无执行事件" : "此节点暂无执行事件"));
    return;
  }
  if (!rows.size) list.replaceChildren();
  for (const [seq, row] of rows) {
    if (!data.has(seq)) {
      row.remove();
      rows.delete(seq);
    }
  }
  // Keep existing details elements mounted so polling preserves focus and expansion.
  let next = null;
  for (const [seq, { event, args }] of data) {
    if (!rows.has(seq)) {
      const row = makeRow(event, args, debug);
      list.insertBefore(row, next);
      rows.set(seq, row);
    }
    next = rows.get(seq);
  }
  if (top) list.scrollTop = top + list.scrollHeight - height;
}
