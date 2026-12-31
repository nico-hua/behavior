import { $, badge, element, localTime, duration, message, poll, request, toast } from "./api.js";
import { renderDag } from "./dag.js";
import { renderEvents } from "./events.js";

const states = {
  planning: ["规划中","busy"], planned: ["仅规划完成","busy"], running: ["执行中","busy"],
  cancelling: ["取消中","warn"], succeeded: ["执行成功","good"], failed: ["失败","bad"],
  unconfirmed: ["证据不足","warn"], interrupted: ["执行中断","warn"], cancelled: ["已取消","warn"],
};
const active = status => ["running", "planning", "cancelling"].includes(status);
const validId = id => /^[a-f0-9]{32}$/.test(id);
const explain = error => error === "missing_report" ? "机器人未上报执行结果（missing_report）" : error;
const hashId = () => new URLSearchParams(location.hash.slice(1)).get("task");

const count = n => Number.isFinite(n) ? n.toLocaleString("zh-CN") : "—";
function usageTotal(usage) {
  const tokens = usage.total_tokens == null ? "Token 未返回" :
    (usage.missing_usage_calls ? "已知 " : "") + count(usage.total_tokens) + " Token";
  return [count(usage.calls) + " 次调用", tokens, "累计 " + (usage.duration_ms / 1000).toFixed(2) + " 秒"].join(" · ");
}

function usageRow(label, usage) {
  const row = element("div", "", "usage-row");
  const title = element("div", "", "row");
  title.append(element("b", label), element("span", usageTotal(usage)));
  const details = ["输入 " + count(usage.prompt_tokens), "输出 " + count(usage.completion_tokens),
    "思考 " + count(usage.reasoning_tokens), "缓存命中 " + count(usage.cache_hit_tokens)];
  if (usage.failed_calls) details.push(usage.failed_calls + " 次请求失败");
  if (usage.missing_usage_calls) details.push(usage.missing_usage_calls + " 次未返回总用量");
  row.append(title, element("div", details.join(" · "), "small"));
  return row;
}

function modelUsage(run) {
  const box = $("model-usage");
  const usage = run.model_usage;
  box.hidden = !usage?.total;
  if (box.hidden) return;
  const key = JSON.stringify(usage);
  if (box.dataset.run !== run.id) box.open = false;
  if (box.dataset.key === key && box.dataset.run === run.id) return;
  box.dataset.run = run.id;
  box.dataset.key = key;
  $("usage-total").textContent = usageTotal(usage.total);
  const rows = [["整条任务", usage.total], ["中心规划", usage.planner], ["机器人执行", usage.agent],
    ...Object.entries(usage.robots || {})];
  $("usage-rows").replaceChildren(...rows.filter(([, stats]) => stats).map(([label, stats]) => usageRow(label, stats)));
}

export function createTasks(refreshHealth, fillInstruction) {
  let selected = null, historyRows = [];
  const dialog = $("history-dialog");

  function timeline() {
    const nodeId = selected?.nodeId;
    renderEvents($("events"), selected?.events || [], {nodeId, debug:$("debug").checked});
    $("count").textContent = (nodeId ? "· 节点" : "") + " " + $("events").querySelectorAll(".ev-row").length;
    $("all-events").hidden = !nodeId;
  }
  function nodeDetail(run, steps, id) {
    const node = steps.find(t => t.id === id);
    const target = $("node");
    target.hidden = !node;
    if (!node) return;
    const row = Object.hasOwn(run.tasks || {}, id) ? run.tasks[id] : null;
    const key = JSON.stringify([node, row]);
    if (target.dataset.key === key) return;
    target.dataset.key = key;
    const title = element("div", "", "row");
    title.append(element("b", node.robot_id + " · " + id));
    if (row?.ended_at) title.append(element("span", duration(row.started_at, row.ended_at), "small"));
    target.replaceChildren(title, element("p", node.description));
    if (node.depends_on?.length) target.append(element("p", "前置节点  " + node.depends_on.join("、"), "muted"));
    if (row?.summary) target.append(element("p", row.summary));
    if (row?.failure_reason) target.append(element("p", explain(row.failure_reason), "alert"));
    if (row?.model_usage) target.append(usageRow("本节点模型用量", row.model_usage));
    if (row?.task_id) target.append(element("code", "子任务 ID  " + row.task_id));
  }
  function reports(run, steps) {
    const box = $("outcome");
    if (run.status !== "succeeded" || selected.nodeId) {
      box.hidden = true;
      return;
    }
    if (box.dataset.run === run.id) {
      box.hidden = !$("reports").childElementCount;
      return;
    }
    const parents = new Set(steps.flatMap(s => s.depends_on || []));
    const summaries = steps.filter(step => !parents.has(step.id) && run.tasks?.[step.id]?.summary);
    box.hidden = !summaries.length;
    box.open = false;
    box.dataset.run = run.id;
    $("reports").replaceChildren(...summaries.flatMap(step => [
      element("b", step.robot_id + " · " + step.id), element("p", run.tasks[step.id].summary),
    ]));
  }
  function paint() {
    const run = selected?.run;
    $("empty-run").hidden = !!run;
    $("run").hidden = $("run-state").hidden = !run;
    timeline();
    if (!run) return;
    $("run-label").textContent = active(run.status) ? "当前任务" : "历史任务";
    badge($("run-state"), ...(states[run.status] || [run.status]));
    $("cancel").hidden = !active(run.status);
    $("cancel").disabled = run.status === "cancelling";
    $("run-instruction").textContent = run.instruction;
    $("run-id").textContent = run.id.slice(0,8);
    $("run-copy").title = run.id + " · 复制完整 ID";
    $("run-scene").textContent = run.scene_id || "";
    $("run-start").textContent = localTime(run.started_at);
    $("duration").textContent = duration(run.started_at, run.ended_at);
    message("run-error", explain(run.error));
    modelUsage(run);
    const steps = run.plan?.tasks || [];
    const total = steps.length;
    $("progress").textContent = run.status === "planned" ? total + " 个节点 · 未派发，执行时将重新规划" :
      total ? (run.summary?.succeeded || 0) + " / " + total + " 节点成功" : "";
    if (run.plans?.length > 1) {
      $("progress").textContent += " · 规划 " + run.plans.length + " 次";
    }
    renderDag($("dag"), run, selected.nodeId, node => {
      selected.nodeId = node === selected.nodeId ? null : node;
      paint();
    });
    nodeDetail(run, steps, selected.nodeId);
    reports(run, steps);
    if (run.status === "planned" && !selected.events.length) $("count").textContent = "仅规划";
  }
  const refresh = poll(async () => {
    const item = selected;
    if (!item || document.hidden) return;
    const url = "/tasks/" + item.id;
    const run = await request(url);
    if (item !== selected) return;
    const finished = !active(run.status);
    const wasActive = active(item.run?.status);
    item.run = run;
    paint();
    if (finished && wasActive) {
      refreshHealth();
      if (dialog.open) loadHistory();
    }
    // seq belongs to the whole store and can skip numbers between tasks.
    for (;;) {
      const after = item.events.at(-1)?.seq || 0;
      const {events} = await request(url + "/events?after=" + after + "&limit=200");
      if (item !== selected) return;
      item.events.push(...events);
      if (events.length < 200) break;
    }
    timeline();
    message("tracking-error", "");
    item.done = finished;
  }, () => !selected || selected.done || document.hidden ? null : 1100, error => {
    if (error.status === 404 && selected) selected.done = true;
    message("tracking-error", error.message);
  });

  function open(id, run = null, updateHash = true) {
    if (!validId(id)) return;
    if (updateHash) history.replaceState(null, "", "#task=" + id);
    dialog.close();
    message("tracking-error", "");
    selected = {id, run, events:[], nodeId:null, done:false};
    $("empty-run").textContent = "正在读取任务…";
    $("cancel").hidden = true;
    paint();
    refresh();
    if (updateHash) refreshHealth();
  }
  function list() {
    const query = $("query").value.trim().toLowerCase();
    const rows = historyRows.filter(row => [row.id, row.instruction, row.scene_id, states[row.status]?.[0]]
      .some(value => value?.toLowerCase().includes(query)));
    $("history-list").replaceChildren(...rows.map(row => {
      const button = element("button");
      button.setAttribute("aria-current", String(selected?.id === row.id));
      const top = element("div", "", "row");
      const state = element("span", "", "pill");
      badge(state, ...(states[row.status] || [row.status]));
      top.append(element("code",row.id.slice(0,8)),state);
      const when = localTime(row.started_at);
      const meta = [row.scene_id, when, duration(row.started_at,row.ended_at), row.plan_only ? "仅规划" : ""];
      button.append(top, element("strong", row.instruction), element("span", meta.filter(Boolean).join("  ·  "), "small"));
      button.onclick = () => open(row.id);
      return button;
    }));
    $("history-message").textContent = rows.length ? rows.length + " 条记录，按开始时间倒序排列" : "未找到匹配的任务";
  }
  async function loadHistory() {
    $("history-message").textContent = "正在读取历史…";
    try {
      const {runs} = await request("/tasks?details=true&limit=200");
      historyRows = runs;
      list();
    } catch (error) { $("history-message").textContent = error.message; }
  }
  $("history-open").onclick = () => {
    $("query").value = "";
    dialog.showModal();
    loadHistory();
  };
  $("reload").onclick = loadHistory;
  $("query").oninput = list;
  $("search").onsubmit = async event => {
    event.preventDefault();
    const id = $("query").value.trim().toLowerCase();
    if (validId(id)) {
      try { open(id, await request("/tasks/" + id)); }
      catch (error) { $("history-message").textContent = error.message; }
    } else list();
  };
  $("reuse").onclick = () => fillInstruction(selected.run.instruction);
  $("run-copy").onclick = async () => {
    const id = selected.id;
    try {
      await navigator.clipboard.writeText(id);
      toast("任务 ID 已复制");
    } catch {
      // Clipboard API is normally unavailable over HTTP on a LAN.
      const text = element("textarea");
      text.value = id;
      document.body.append(text);
      text.select();
      const copied = document.execCommand("copy");
      text.remove();
      if (copied) toast("任务 ID 已复制");
      else window.prompt("请复制完整任务 ID", id);
      $("run-copy").focus({preventScroll:true});
    }
  };
  $("debug").onchange = timeline;
  $("all-events").onclick = () => { selected.nodeId = null; paint(); };
  window.addEventListener("hashchange", () => open(hashId(), null, false));
  timeline();
  return {
    open, refresh,
    get id() { return selected?.id; },
    async restore(activeId) {
      const id = hashId();
      if (validId(id)) open(id, null, false);
      else if (activeId) open(activeId, null, false);
      else {
        const {runs} = await request("/tasks?limit=1");
        if (!selected && runs.length) open(runs[0].id, null, false);
      }
    },
  };
}
