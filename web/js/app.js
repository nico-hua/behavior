import { $, badge, confirmAction, message, poll, request, toast } from "./api.js";
import { createScene } from "./scene.js";
import { createTasks } from "./tasks.js";

let health = null, sending = false, restored = false;
let resetting = sessionStorage.getItem("resetId");
const input = $("instruction");
const tasks = createTasks(() => refresh(), fillInstruction);
const scene = createScene(() => health, () => refresh());

function fillInstruction(text) {
  input.value = text;
  input.focus();
  controls();
}

function controls() {
  const h = health;
  const busy = sending || h?.busy || !!resetting;
  const canPlan = h?.planner_configured && h.simulation_ready && !busy && !h.requires_reset
    && (h.ready || !h.agent_configured);
  const hasText = !!input.value.trim();
  $("plan").disabled = !canPlan || !hasText;
  $("execute").disabled = !h?.ready || busy || !hasText;
  $("reset").disabled = !h?.simulation_ready || busy;
  $("active-panel").hidden = !h?.active_task_id || tasks.id === h.active_task_id;
  $("hint").textContent = busy ? resetting ? "场景重置中" : sending ? "请求中" : "等待当前操作结束" :
    input.value.length ? input.value.length + " / 4096" : "仅规划不会驱动机器人";
}

function status() {
  const h = health;
  $("scene-name").textContent = h?.scene_id || "—";
  const checks = [
    ["simulation", "仿真", h?.simulation_ready],
    ["planner", "规划模型", h?.planner_configured],
    ["agent", "机器人模型", h?.agent_configured],
  ];
  for (const [id,name,value] of checks) {
    $(id).dataset.ok = String(value);
    $(id).textContent = name + (!h ? "未知" : value ? id === "simulation" ? "就绪" : "已配置" :
      id === "simulation" ? "加载中" : "未配置");
  }
  let note = "";
  let label = "可下发任务", tone = "good";
  if (!h) {
    label = "连接中断"; tone = "bad"; note = "正在重新连接中心服务。上次查询的任务结果可能已变化。";
  } else if (resetting || h.busy) {
    label = h.active_task_id ? "任务进行中" : "操作进行中"; tone = "busy";
  } else if (!h.simulation_ready) {
    label = "等待仿真"; tone = "warn"; note = h.detail || "正在加载场景…";
  } else if (h.requires_reset) {
    label = "需要重置"; tone = "bad"; note = "存在未确认的动作，请确认机器人已停止后重置场景。";
  } else if (!h.ready) {
    label = "暂不可执行"; tone = "warn";
    note = !h.planner_configured ? "请检查根目录 .env 中的 PLANNER_* 配置。" :
      !h.agent_configured ? "机器人模型未配置，当前仅支持规划。" : "正在等待机器人空闲。";
  }
  badge($("connection"),label,tone);
  message("notice", note);
  controls();
}

async function checkReset() {
  if (!resetting) return;
  try {
    const row = await request("/resets/" + resetting);
    if (["queued","running"].includes(row.status)) return;
    toast(row.status === "succeeded" ? "场景已恢复初始状态，任务历史已保留。" :
      "重置失败 · " + (row.error || row.status));
  } catch (error) {
    if (error.status !== 404) return;
    toast("重置记录已失效，请检查当前现场。");
  }
  resetting = null;
  sessionStorage.removeItem("resetId");
  scene.sync(true);
}

const refresh = poll(async () => {
  const previous = health;
  health = await request("/health");
  await checkReset();
  if (!restored) {
    await tasks.restore(health.active_task_id);
    restored = true;
  } else if (health.active_task_id && !tasks.id) {
    tasks.open(health.active_task_id, null, false);
  }
  status();
  scene.sync(previous?.busy !== health.busy || !previous);
}, () => document.hidden ? 15000 : resetting ? 1000 : health?.busy || !health?.simulation_ready ? 2000 : 5000,
() => { health = null; status(); scene.sync(); });

async function perform(action) {
  if (sending) return;
  sending = true;
  controls();
  try { await action(); }
  catch (error) { toast(error.message); }
  finally { sending = false; controls(); refresh(); }
}

function submit(planOnly) {
  const task = input.value.trim();
  if (!task || sending) return;
  perform(async () => {
    const run = await request("/tasks", "POST", {task, plan_only:planOnly});
    if (health) health = {...health, busy:true, ready:false, active_task_id:run.id};
    tasks.open(run.id, {...run, instruction:task, scene_id:health?.scene_id, tasks:{}});
    if (!planOnly && input.value.trim() === task) input.value = "";
  });
}
async function cancel(id) {
  if (!id || !await confirmAction("取消任务", "将停止后续派发，并等待机器人确认停止。任务 ID 为 " + id, "确认取消")) return;
  perform(async () => {
    await request("/tasks/" + id + "/cancel", "POST");
    toast("取消请求已受理，正在等待确认。");
    if (tasks.id === id) tasks.refresh();
  });
}

$("plan").onclick = () => submit(true);
$("execute").onclick = () => submit(false);
$("cancel").onclick = () => cancel(tasks.id);
$("active-cancel").onclick = () => cancel(health?.active_task_id);
$("active-go").onclick = () => tasks.open(health.active_task_id);
$("reset").onclick = async () => {
  const session = health?.session;
  if (!await confirmAction("重置整个场景", "所有机器人和物体都会恢复到初始位置。任务历史将保留。", "确认重置")) return;
  if (session !== health?.session || $("reset").disabled) return toast("场景状态已变化，请重新确认。");
  perform(async () => {
    const row = await request("/reset", "POST");
    resetting = row.id;
    sessionStorage.setItem("resetId",row.id);
    toast("重置请求已受理。");
  });
};
$("examples").onchange = e => {
  if (e.target.value) fillInstruction(e.target.value);
  e.target.selectedIndex = 0;
};
input.oninput = controls;
document.querySelectorAll("[data-close]").forEach(b => b.onclick = () => b.closest("dialog").close());
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { refresh(); tasks.refresh(); scene.sync(true); }
});
refresh();
