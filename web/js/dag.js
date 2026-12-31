// The plan defines the graph. Runner rows are optional, including for plan-only runs.
const labels = new Map(Object.entries({
  planned: "未派发", pending: "等待中", running: "执行中", succeeded: "成功",
  failed: "失败", skipped: "已跳过", cancelled: "已取消", unknown: "动作未确认",
  unconfirmed: "证据不足", not_applicable: "条件不符",
}));

// Keep planner order within each layer, even when a parent occurs after its child.
export function dagLayers(tasks) {
  const remaining = new Map(tasks.map(task => [task.id, task]));
  if (remaining.size !== tasks.length) return [];
  const visited = new Set();
  const layers = [];
  while (remaining.size) {
    const ready = [...remaining.values()].filter(task =>
      (task.depends_on ?? []).every(id => visited.has(id)));
    if (!ready.length) return []; // Malformed archived graph, e.g. a missing parent.
    for (const task of ready) {
      visited.add(task.id);
      remaining.delete(task.id);
    }
    layers.push(ready);
  }
  return layers;
}

function element(tag, className, text) {
  const item = document.createElement(tag);
  item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

const svgNS = "http://www.w3.org/2000/svg";
const views = new WeakMap();

// All buttons share the board as their offset parent, independent of scrolling.
function drawEdges({ board, buttons, edges }) {
  if (!board.clientWidth) return;
  const vertical = getComputedStyle(board).flexDirection === "column";
  const boxes = new Map();
  for (const [id, button] of buttons) {
    const { offsetLeft: x, offsetTop: y, offsetWidth: w, offsetHeight: h } = button;
    boxes.set(id, vertical ? { x: y, y: x, w: h, h: w } : { x, y, w, h });
  }
  const point = (x, y) => vertical ? `${y},${x}` : `${x},${y}`;
  for (const { from, to, path, skip, port } of edges) {
    const a = boxes.get(from), b = boxes.get(to);
    const x = a.x + a.w, y = a.y + a.h / 2;
    const u = b.x - 4, v = b.y + b.h * port;
    const mid = (x + u) / 2;
    // Longer dependencies use the free gutter above the intermediate layers.
    const route = skip
      ? `L${point(x+14,y)} L${point(x+14,9)} L${point(u-14,9)} L${point(u-14,v)} L${point(u,v)}`
      : `C${point(mid,y)} ${point(mid,v)} ${point(u,v)}`;
    path.setAttribute("d", `M${point(x,y)} ${route} M${point(u-5,v-4)} L${point(u,v)} L${point(u-5,v+4)}`);
  }
}

function makeGraph(container, layers) {
  const board = element("div", "dag-board");
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("aria-hidden", "true");
  board.append(svg);
  const buttons = new Map(), ranks = new Map(), edges = [];
  const graph = { board, buttons, edges };
  let number = 0;
  for (const [rank, tasks] of layers.entries()) {
    const column = element("div", "dag-layer");
    board.append(column);
    for (const task of tasks) {
      ranks.set(task.id, rank);
      const button = element("button", "dag-node");
      button.type = "button";
      button.dataset.nodeId = task.id;
      button.title = `${task.robot_id} · ${task.id} · ${task.description}`;
      button.append(
        element("span", "dag-number", String(++number).padStart(2, "0")),
        element("span", "dag-robot", task.robot_id),
        element("span", "dag-state"),
        element("span", "dag-description", task.description),
      );
      button.addEventListener("click", () => graph.onSelect?.(task.id));
      column.append(button);
      buttons.set(task.id, button);

      const parents = task.depends_on ?? [];
      for (const [i, from] of parents.entries()) {
        const path = document.createElementNS(svgNS, "path");
        const skip = rank - ranks.get(from) > 1;
        edges.push({ from, to: task.id, path, skip, port: (i+1)/(parents.length+1) });
        svg.append(path);
      }
    }
  }
  if (layers.every(layer => layer.length === 1)) board.classList.add("dag-chain");
  if (edges.some(edge => edge.skip)) board.classList.add("dag-bypass");
  const viewport = element("div", "dag-viewport");
  viewport.append(board);
  container.replaceChildren(viewport);
  graph.observer = new ResizeObserver(() => drawEdges(graph));
  graph.observer.observe(board);
  drawEdges(graph);
  return graph;
}

export function renderDag(container, run, selectedNodeId, onSelect) {
  const tasks = run?.plan?.tasks ?? [];
  const key = JSON.stringify([run?.id, tasks]);
  let graph = views.get(container);
  // Reuse nodes during polling so keyboard focus and scroll position survive.
  if (graph?.key !== key || !container.contains(graph.board)) {
    graph?.observer.disconnect();
    views.delete(container);
    const layers = dagLayers(tasks);
    if (!layers.length) {
      let message = "暂无任务图";
      if (tasks.length) message = "节点依赖不完整，无法展示任务图";
      else if (run?.status === "planning") message = "中心规划器正在分配任务…";
      else if (run) message = "本次任务未生成计划";
      container.replaceChildren(element("div", "dag-empty", message));
      return;
    }
    graph = makeGraph(container, layers);
    graph.key = key;
    views.set(container, graph);
  }
  graph.onSelect = onSelect;
  const fallback = run.plan_only || run.status === "planned" ? "planned"
    : run.status === "running" ? "pending" : "skipped";
  for (const [id, button] of graph.buttons) {
    const status = run.tasks?.[id]?.status ?? fallback;
    const state = labels.has(status) ? status : "unknown";
    if (button.dataset.status !== state) {
      button.dataset.status = state;
      button.querySelector(".dag-state").textContent = labels.get(state);
    }
    button.setAttribute("aria-pressed", String(id === selectedNodeId));
  }
  for (const { path, from, to } of graph.edges) {
    path.classList.toggle("dag-connected", from === selectedNodeId || to === selectedNodeId);
  }
}
