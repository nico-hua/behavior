export const $ = id => document.getElementById(id);
export function element(tag, text = "", className = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  if (className) item.className = className;
  return item;
}

export function message(id, text) {
  $(id).hidden = !text;
  $(id).textContent = text || "";
}

export function badge(target, text, tone = "") {
  target.textContent = text;
  target.dataset.tone = tone;
}

let expiry;
export function toast(text) {
  message("toast", text);
  clearTimeout(expiry);
  expiry = setTimeout(() => message("toast", ""), 5200);
}

export function confirmAction(title, details, action) {
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = details;
  $("confirm").textContent = action;
  const dialog = $("confirm-dialog");
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise(resolve => dialog.addEventListener("close",
    () => resolve(dialog.returnValue === "yes"), {once: true}));
}

export async function request(path, method = "GET", body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(path, {
      method, signal: controller.signal, cache: "no-store",
      headers: body ? {"Content-Type": "application/json"} : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await response.json();
    if (response.ok) return data;
    let detail = data.detail;
    if (Array.isArray(detail)) detail = detail.map(item => item.msg).join(" · ");
    const active = detail?.active_task_id;
    const reason = active ? "已有活动任务 " + active : detail || "请求失败";
    throw Object.assign(new Error(response.status + " · " + reason), {status: response.status, active});
  } catch (error) {
    if (error.status) throw error;
    throw new Error(method === "GET" ? "连接中断，正在重试" : "响应未确认，请先查看现场和任务历史，避免重复操作。");
  } finally {
    clearTimeout(timeout);
  }
}

// Schedule the next read only after the current one finishes, including on reconnect.
export function poll(action, delay, onError) {
  let timer, pending = false, again = false;
  async function refresh() {
    clearTimeout(timer);
    if (pending) { again = true; return; }
    pending = true;
    try { await action(); }
    catch (error) { onError(error); }
    finally {
      pending = false;
      const ms = again ? 0 : delay();
      again = false;
      if (ms !== null) timer = setTimeout(refresh, ms);
    }
  }
  return refresh;
}

export const localTime = value => new Date(value).toLocaleString("zh-CN", {hour12:false});
export function duration(start, end) {
  if (!start) return "";
  const s = Math.max(0, Math.round(((end ? Date.parse(end) : Date.now()) - Date.parse(start)) / 1000));
  return (s >= 60 ? Math.floor(s/60) + " 分 " : "") + (s % 60) + " 秒";
}
