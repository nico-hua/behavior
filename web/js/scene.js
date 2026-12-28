import { $, element, badge, request, message, poll } from "./api.js";

const point = coords => coords?.map(x => Math.abs(x) < .005 ? "0.00" : x.toFixed(2)).join(", ") || "—";
const names = (ids, dict) => ids.map(id => dict.get(id) || id).join("、");

function rows(id, items, describe) {
  const root = $(id);
  $(id + "-tab").querySelector("span").textContent = items.length;
  if (!items.length) {
    root.replaceChildren(element("div", "暂无数据", "empty"));
    return;
  }
  if (root.children[0]?.classList.contains("empty")) root.replaceChildren();
  while (root.children.length > items.length) root.lastChild.remove();
  items.forEach((item, i) => {
    let detail = root.children[i];
    if (!detail) {
      detail = element("details", "", "entity");
      root.append(detail);
    }
    const [title, tag, tone, info, extra] = describe(item);
    const key = JSON.stringify([title, tag, tone, info, extra]);
    if (detail.dataset.content === key) return;
    detail.dataset.content = key;
    const summary = element("summary");
    const row = element("div", "", "row");
    const label = element("span", "", "pill");
    badge(label, tag, tone);
    row.append(element("strong", title), label);
    summary.append(row, element("p", info));
    detail.replaceChildren(summary, ...extra.filter(Boolean).map(line => element("p", line)));
  });
}

function entities(robots, objects) {
  rows("robots", Object.values(robots), robot => {
    const active = robot.busy || robot.agent_task_id;
    const yaw = Number.isFinite(robot.yaw_rad) ? "  ·  朝向 " + Math.round(robot.yaw_rad*180/Math.PI) + "°" : "";
    const phase = robot.active_phase || (robot.busy ? "动作中" : "执行任务");
    return [robot.id + "  ·  " + robot.type, active ? phase : "空闲", active ? "busy" : "good",
      "位置 (" + point(robot.position_m) + ") m" + yaw, [
        robot.description, "子任务 " + (robot.agent_task_id || "—"),
        "物理动作 " + (robot.active_action_id || "—"),
        robot.workspace?.reachable_surfaces && "可达 " + robot.workspace.reachable_surfaces.join("、"),
      ]];
  });
  const dict = new Map(objects.map(o => [o.id, o.name]));
  rows("objects", objects, obj => {
    let tag = "场景物体";
    if (obj.held_by) tag = obj.held_by + " 持有";
    else if (obj.inside?.length) tag = "在" + names(obj.inside, dict) + "内";
    else if (obj.on?.length) tag = "在" + names(obj.on, dict) + "上";
    else if (obj.roles?.includes("graspable")) tag = "未持有";
    return [obj.name, tag, obj.held_by ? "busy" : tag.startsWith("在") ? "good" : "",
      obj.id + "  ·  (" + point(obj.position_m) + ") m", [obj.category, obj.roles?.join(" · ")]];
  });
}

// Derive prompts from this world's robots, movable items and destinations.
function examples(scene, robots) {
  const select = $("examples");
  const choices = [new Option("填入示例", "")];
  // These coordinated workcells require a complete handoff, not a single transfer.
  const mission = {
    dual_buffer_swap: ["双机器人物品交换", "请交换蓝桌上的易拉罐和棕桌上的水瓶，完成后两个中转台都要清空。"],
    inspection_delivery: ["智能巡检与配送", "先看会议室门口的标识牌。绿色就送水，红色就停止配送并告诉我。看不清时也不要进入。"],
    kitchen_preparation: ["厨房取物与备餐", "从储物柜取出牛奶，把牛奶和工作台上的矿泉水一起放到早餐桌，最后关好柜门。"],
    warehouse_transport: ["智能仓储物流", "将高架上的商品运到出货区的绿色工作台，卸货后让运输机器人返回装货站。"],
    collaborative_packing: ["多机器人协同装箱", "收集高架上的饮用水和工作台上的饼干盒、易拉罐，将它们装入蓝色周转箱，再把整箱搬到出货台。"],
  }[scene.scene_id];
  if (mission) choices.push(new Option(...mission));
  const ids = Object.keys(robots);
  if (!mission && ids.length) {
    choices.push(new Option("观察夹爪", "请让 " + ids.join("、") + " 分别观察自己的夹爪并汇报当前状态，无需移动或抓取。"));
    if (ids.length > 1) choices.push(new Option("并行观察并汇总",
      "请让 " + ids.join("、") + " 并行观察各自的夹爪，最后由 " + ids[0] + " 汇总所有结果。"));
  }
  const objects = scene.objects;
  const byId = new Map(objects.map(o => [o.id, o.name]));
  const hotel = scene.scene_id === "hotel_turnover";
  if (hotel) {
    const on = (id, surface) => objects.some(o => o.id === id && !o.held_by && o.on?.includes(surface));
    if (on("can", "destination_table")) {
      if (on("water_bottle", "high_shelf")) {
        choices.push(new Option("客房清理与补给", "请清走客厅绿色桌上的易拉罐，送到回收台。再把高架上的新水瓶直立放在绿色桌中央。"));
      }
      choices.push(new Option("易拉罐 → 回收台", "请把绿色目标桌上的易拉罐送到回收台。"));
    } else if (on("can", "return_table") &&
               (on("water_bottle", "high_shelf") || on("water_bottle", "handoff_table"))) {
      choices.push(new Option("水瓶 → 绿色目标桌", "请把水瓶直立放到绿色目标桌中央。"));
    }
  }
  const destinations = objects.filter(o => o.roles?.includes("navigation_station"));
  for (const obj of objects.filter(o => !mission && !hotel && o.roles?.includes("graspable"))) {
    const source = obj.on?.[0];
    const target = destinations.find(o => o.roles.includes("container") && !obj.inside?.includes(o.id))
      || destinations.findLast(o => o.roles.includes("surface") && o.id !== source);
    if (!target) continue;
    const inside = target.roles.includes("container");
    const item = (source ? byId.get(source) + "上的" : "") + obj.name;
    choices.push(new Option(obj.name + " → " + target.name,
      "请把" + item + (inside ? "放入" + target.name + "。" : "送到" + target.name + "上，保持物体直立。")));
  }
  const key = JSON.stringify(choices.map(o => o.value));
  if (select.dataset.choices !== key) {
    select.replaceChildren(...choices);
    select.dataset.choices = key;
  }
}

export function createScene(getHealth, refreshHealth) {
  let scene = null, viewId = null, session = null;
  const form = $("camera-form");
  const fields = [["camera_eye", "相机位置"], ["camera_target", "注视目标"]];
  for (const [name, label] of fields) {
    const group = element("fieldset");
    group.append(element("legend", label));
    for (const axis of "XYZ") {
      const input = element("input");
      Object.assign(input, {type:"number", name:name+axis, required:true, step:"any"});
      const field = element("label", axis);
      field.append(input);
      group.append(field);
    }
    $("coordinates").append(group);
  }
  function fill(view) {
    for (const [name] of fields) {
      Array.from("XYZ").forEach((axis,i) => {form.elements[name+axis].value = view[name][i];});
    }
    form.elements.focal_length_mm.value = view.focal_length_mm;
  }
  function cameraAvailability() {
    $("camera-open").disabled = !scene?.ready || !getHealth()?.simulation_ready || !!viewId;
  }
  $("camera-open").onclick = () => {
    fill(scene.viewer?.status === "succeeded" ? scene.viewer : scene.default_viewer);
    message("camera-error", "");
    $("camera-dialog").showModal();
  };
  $("default-view").onclick = () => fill(scene.default_viewer);
  form.onsubmit = async event => {
    event.preventDefault();
    const view = { focal_length_mm: form.elements.focal_length_mm.valueAsNumber };
    for (const [name] of fields) view[name] = Array.from("XYZ", axis => form.elements[name+axis].valueAsNumber);
    if (Math.hypot(...view.camera_eye.map((x,i) => x - view.camera_target[i])) < 1e-6) {
      message("camera-error","相机位置与注视目标不能重合。"); return;
    }
    const submit = form.querySelector(".primary");
    submit.disabled = true;
    try {
      const row = await request("/viewer/camera", "PUT", view);
      viewId = row.id;
      message("camera-status", "正在调整视角…");
      $("camera-dialog").close();
      cameraAvailability();
      refresh();
    } catch (error) { message("camera-error", error.message); }
    finally { submit.disabled = false; }
  };
  $("stream-open").onclick = () => {
    const s = getHealth()?.stream || {};
    $("stream-info").replaceChildren(...(s.server ? [
      "服务器   " + s.server,
      "信令端口   " + s.signal_transport + " " + s.signal_port,
      "媒体端口   " + s.media_transport + " " + s.media_port,
      s.extension_enabled ? "扩展已启用，请在客户端输入服务器地址连接。" : "当前未启用 WebRTC 扩展。",
    ] : ["尚未取得 WebRTC 连接信息。"]).map(line => element("p", line)));
    $("stream-dialog").showModal();
  };
  for (const id of ["robots", "objects"]) {
    $(id + "-tab").onclick = () => {
      for (const tab of ["robots", "objects"]) {
        $(tab).hidden = tab !== id;
        $(tab + "-tab").setAttribute("aria-pressed", tab === id);
      }
    };
  }
  $("picture").onclick = () => {
    $("zoom").src = $("overview").src;
    $("zoom-dialog").showModal();
  };
  function noFrame(reason) {
    $("picture").disabled = true;
    $("overview").hidden = true;
    message("placeholder", reason);
    $("frame").textContent = "暂无画面";
    $("zoom-dialog").close();
  }
  const frame = poll(async () => {
    if (!session || document.hidden || !getHealth()?.simulation_ready) return;
    const sid = session;
    const img = new Image();
    img.src = "/scene/overview.jpg?t=" + Date.now();
    await img.decode();
    if (sid !== session) return;
    $("picture").disabled = false;
    $("overview").replaceWith(Object.assign(img, {id:"overview", alt:"当前场景的全景快照"}));
    if ($("zoom-dialog").open) $("zoom").src = img.src;
    $("placeholder").hidden = true;
    $("frame").textContent = "快照 · " + new Date().toLocaleTimeString("zh-CN",{hour12:false});
  }, () => document.hidden || !session ? null : getHealth()?.busy ? 1000 : 3000,
  () => noFrame("全景图暂不可用"));
  const refresh = poll(async () => {
    if (!session || document.hidden) return;
    const [snapshot, robots] = await Promise.all([request("/scene"), request("/robots")]);
    if (snapshot.session !== session) return;
    scene = snapshot;
    entities(robots, scene.objects);
    examples(scene, robots);
    $("description").textContent = scene.description;
    $("session").textContent = "Session " + scene.session;
    const view = scene.viewer;
    if (viewId && view) {
      if (view.id !== viewId) {
        message("camera-status", "视角已被其他请求更新。");
        viewId = null;
      } else if (!["queued", "running"].includes(view.status)) {
        message("camera-status", view.status === "succeeded" ? "已应用新视角" : "调整失败 · " + view.error);
        viewId = null;
        frame();
      }
    }
    cameraAvailability();
  }, () => document.hidden || !session ? null : viewId ? 600 : getHealth()?.busy ? 2000 : 5000,
  () => { $("camera-open").disabled = true; $("frame").textContent = "状态更新中断"; refreshHealth(); });
  return {
    sync(force = false) {
      const health = getHealth();
      const next = health?.simulation_ready ? health.session : null;
      if (session !== next) {
        session = next;
        scene = viewId = null;
        noFrame("等待全景相机就绪");
        entities({}, []);
        $("description").textContent = $("session").textContent = "";
        $("camera-dialog").close();
        $("examples").replaceChildren(new Option("填入示例", ""));
        delete $("examples").dataset.choices;
        message("camera-status", "");
        force = true;
      }
      cameraAvailability();
      if (force) { refresh(); frame(); }
    },
  };
}
