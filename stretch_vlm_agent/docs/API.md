# Stretch HTTP 接口手册

在仿真服务器的 **Bash** 终端执行示例。机器人、双摄和 VLM Agent 的 HTTP 地址均为 `http://127.0.0.1:18765`。下列 `curl` 可以单独复制执行。每次提交后保存返回的 ID。自然语言任务使用任务 ID 查询，手动技能和重置使用动作 ID 查询。

| 想做什么 | 接口 |
| --- | --- |
| 让机器人执行一段自然语言指令 | `POST /tasks`、`GET /tasks/{task_id}` |
| 查看模型配置和当前任务 | `GET /agent/health` |
| 查看仿真就绪状态、当前动作或会话 | `GET /health`、`GET /status` |
| 列出场景物品，读取底盘坐标 | `GET /scene/objects`、`GET /robot/pose` |
| 获取头部、腕部画面 | `GET /cameras/head`、`GET /cameras/wrist` |
| 手动执行一个机器人技能 | `POST /actions`、`GET /actions/{action_id}` |
| 恢复当前场景的启动状态 | `POST /reset`，通过 `GET /actions/{action_id}` 查询结果 |

## 自然语言任务

### `POST /tasks` · 下发任务

将中文或其他自然语言描述放在 JSON 字符串 `task` 中。服务受理后返回 **HTTP 202**，正文含 `id`、`status`、`created_at`、`message_log`。响应头 `Location` 指向本任务的查询路径。一个任务可以包含多次观察和技能调用。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/tasks' \
  -H 'Content-Type: application/json' \
  -d '{"task":"看看蓝色桌上有什么，并说明你依据的是头部还是腕部画面。"}' -w '\n'
```

同一时间只受理一个 Agent 任务。已有任务排队或运行时返回 409，可先查看 `GET /agent/health` 的 `active_task_id`。任务描述为空、类型不对或有额外字段时返回 400。Agent 未启动或模型配置未填完整时可能返回 503。

### `GET /tasks/{task_id}` · 查询任务结果和轨迹

一起复制下面两行，按提示粘贴提交任务返回的 `id`（不含引号）。任务运行中也可以执行这条命令，稍后再查同一 ID 即可看到新增步骤。

```bash
read -r -p '请粘贴任务 ID 并回车：' task_id &&
  curl --noproxy '*' -sS "http://127.0.0.1:18765/tasks/$task_id" -w '\n'
```

| 返回字段 | 含义 |
| --- | --- |
| `status` | 初始为 `queued`，执行中为 `running`。终态包括 `succeeded`（模型已给出最终答复）、`incomplete`（如超时、空答复或动作结果未知）和 `failed`（如模型请求失败） |
| `task`、`answer`、`error` | 原始任务、Agent 最终答复和错误信息 |
| `created_at`、`started_at`、`ended_at` | 任务受理、开始和结束的 UTC 时间 |
| `steps` | 按时间排列的观测、模型调用、工具调用和工具结果。物理动作结果中的 `action_id` 可用于查询该动作 |
| `message_log` | 消息文件相对于任务归档根目录的路径。默认根目录为项目下的 `records/tasks/`。同次任务的原图在 `<任务ID>/images/`，历史任务可能返回 `null` |

任务 ID 格式错误或不存在时返回 404。查询已结束的任务仍返回 HTTP 200。正文的 `status` 描述 Agent 运行状态，`answer` 保存模型的答复。用户目标是否实现可结合消息、机载图像和动作记录独立复核。归档结构、双摄消息和录像方法见[Agent 使用指南](AGENT_GUIDE.md)。

### `GET /agent/health` · 查看 Agent 是否可接单

```bash
curl --noproxy '*' -sS 'http://127.0.0.1:18765/agent/health' -w '\n'
```

查看 `configured`、`model`、`busy` 和 `active_task_id`。`configured: true` 表示模型参数已填写，凭证和模型名能否完成推理由实际任务验证。Agent 进程不可达时返回 503。

## 仿真与场景观测

### `GET /health` · 查看仿真是否就绪

```bash
curl --noproxy '*' -sS 'http://127.0.0.1:18765/health' -w '\n'
```

`ok: true` 表示机器人 HTTP 服务可响应。`ready: true` 表示仿真已就绪。场景加载期间可以先收到 HTTP 200 和 `ready: false`。

### `GET /status` · 查看当前机器人动作和会话

```bash
curl --noproxy '*' -sS 'http://127.0.0.1:18765/status' -w '\n'
```

`busy` 表示有机器人技能或重置排队或执行，`active_action_id` 和 `last_action_id` 分别标识当前与最近一次动作。场景加载后，`state` 给出 `session`、`scene`、`active_phase`、`base_xy_yaw`、`targets` 和 `reset_count` 等信息。判断整个自然语言任务是否结束，请查询任务 ID。模型推理期间机器人可以暂时空闲。

### `GET /scene/objects` · 列出场景中的物品

```bash
curl --noproxy '*' -sS 'http://127.0.0.1:18765/scene/objects' -w '\n'
```

`objects` 包含当前注册的非机器人物体，也包括地板、墙体等环境对象。每项有对象 `id`、类别 `category`、颜色标签 `color`、是否可作为技能目标的 `skill_target`、世界位置 `position_m`、四元数 `orientation_xyzw` 和轴对齐包围盒 `aabb_m`。包围盒以米为单位，含 `min`、`max`，纯显示对象的值为 `null`。红色方块和两张桌子的颜色标签分别为 `red`、`blue`、`brown`，其他物体可能没有颜色标签。

以下命令用 `jq` 筛出可作为技能参数的对象。

```bash
curl --noproxy '*' -fsS 'http://127.0.0.1:18765/scene/objects' |
  jq '.objects[] | select(.skill_target) | {id, category, color, position_m}'
```

初始布局和技能参数如下。`navigate.target` 可以填表中任意 ID。

| 技能角色 | 对象 ID | 初始摆位 |
| --- | --- | --- |
| 可抓取，可作为放置动作的 `object` | `can`（易拉罐）、`red_cube`（红色方块） | 蓝桌上，红色方块在罐子旁 |
| 可抓取，可作为放置动作的 `object` | `water_bottle`（水瓶） | 棕桌上 |
| `place_on.target` 台面 | `blue_table`、`brown_table` | 两张固定矮桌 |
| `place_in.target` 容器 | `trash_bin` | 桌旁的垃圾桶 |

手动技能调用兼容旧桌名 `source_table`（蓝桌）和 `target_table`（棕桌）。

### `GET /robot/pose` · 获取底盘世界坐标

```bash
curl --noproxy '*' -sS 'http://127.0.0.1:18765/robot/pose' -w '\n'
```

`position_m` 为世界坐标 `[x, y, z]`，单位为米。`orientation_xyzw` 为 `[x, y, z, w]` 顺序的四元数，`yaw_rad` 为绕世界 Z 轴的航向角，单位为弧度。位姿和物品列表都带 `frame`、`session`、`sample_id` 和 UTC 采集时间 `captured_at`。

### `GET /cameras/head` · 保存头部相机图像

读取头部云台最近一帧，保存为当前目录的 `stretch-head.jpg`。命令也会把采样响应头打印到终端。

```bash
curl --noproxy '*' -fsS -D - 'http://127.0.0.1:18765/cameras/head' -o stretch-head.jpg
```

### `GET /cameras/wrist` · 保存腕部相机图像

读取夹爪附近腕部相机最近一帧，保存为 `stretch-wrist.jpg`。

```bash
curl --noproxy '*' -fsS -D - 'http://127.0.0.1:18765/cameras/wrist' -o stretch-wrist.jpg
```

两台相机都返回 640 × 480 的 `image/jpeg`。可用响应头 `X-Sample-Id` 和 `X-Captured-At` 对照两次请求。分别获取的画面可能来自相邻采样。场景初始化或重置期间，上述四个观测接口可能返回 503。单台相机暂时缺帧时，该相机接口也会返回 503。

## 手动执行机器人技能

### `POST /actions` · 提交一个技能

每次发送一个 JSON 对象，`skill` 决定其余参数。受理后返回 **HTTP 202** 和动作记录，其中 `id` 为动作 ID，`operation` 为 `skill`，`status` 初始为 `queued`。复制该 ID，按下节查询执行结果。机器人一次只处理一个技能或重置。有操作在排队或运行时，新的提交返回 409。

**转头观察 `look`。** `pan_deg` 向左为正、向右为负，`tilt_deg` 向上为正、向下为负。数值是相对头部零位的绝对角度，至少提供一项，省略的轴保持原目标。使用整数度时，水平范围为 −223 至 85，俯仰范围为 −87 至 45。这个例子用于在启动摆位观察蓝桌。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"look","pan_deg":-42,"tilt_deg":-38}' -w '\n'
```

成功后，`result.api_result` 中的 `pan_deg`、`tilt_deg` 是实测角度，`target_pan_deg`、`target_tilt_deg` 是目标角度。可再获取头部图像确认视野。

**导航 `navigate`。** 要靠近一个物体，令 `target` 为其对象 ID。下例前往红色方块附近。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"navigate","target":"red_cube"}' -w '\n'
```

也可以按世界坐标导航。`target` 接受 `[x, y]` 或 `[x, y, yaw]`。位置以米为单位，航向以弧度为单位。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"navigate","target":[-0.45,0,0.25]}' -w '\n'
```

**抓取 `pick`。** 靠近目标后，将 `target` 设为 `can`、`red_cube` 或 `water_bottle`。下例抓取红色方块。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"pick","target":"red_cube"}' -w '\n'
```

**放到表面 `place_on`。** `object` 填已抓住的物体，`target` 填目标台面。机器人持有红色方块且到达棕桌旁时，可执行下面的放置动作。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"place_on","object":"red_cube","target":"brown_table"}' -w '\n'
```

**放入容器 `place_in`。** `object` 填已抓住的物体，`target` 填容器。机器人持有红色方块且到达垃圾桶旁时，可执行下面的投放动作。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"place_in","object":"red_cube","target":"trash_bin"}' -w '\n'
```

**原地松爪 `release`。** 在当前位置打开夹爪。如已夹住物体，松开后物体会在此处落下。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"release"}' -w '\n'
```

手动搬运时，每一步先等上一步的动作 ID 返回 `succeeded`。例如，把红色方块放进垃圾桶的顺序是 `navigate(red_cube)`、`pick(red_cube)`、`navigate(trash_bin)`、`place_in(red_cube, trash_bin)`。将前两步的目标和最后一步的持有物换成 `water_bottle`，即可改为搬运水瓶。也可以把完整目标作为一条自然语言任务提交给 Agent。

### `GET /actions/{action_id}` · 查询技能或重置的结果

一起复制下面两行，输入 `POST /actions` 或 `POST /reset` 返回的动作 ID。

```bash
read -r -p '请粘贴动作 ID 并回车：' action_id &&
  curl --noproxy '*' -sS "http://127.0.0.1:18765/actions/$action_id" -w '\n'
```

响应含 `id`、`request`、`operation`、`status`、`result`、`error`，以及提交、开始和结束时间。`queued` 和 `running` 表示尚未结束，终态为 `succeeded`、`failed` 或 `timed_out`。可用 `result.skill_id` 对照仿真日志中的同次技能事件。当前机器人进程保留最近 128 条动作记录。未知、已淘汰或上一会话的动作 ID 返回 404。Agent 已归档任务的结果和步骤可继续通过任务接口查询。

## 场景重置

### `POST /reset` · 恢复启动时的机器人和场景

在当前仿真会话内恢复启动快照。成功后，底盘回到起始位姿，伸缩臂收回，夹爪张开，易拉罐和红色方块回到蓝桌，水瓶回到棕桌，头部恢复启动视角。下面的命令发送一次空请求。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/reset' -w '\n'
```

返回 **HTTP 202** 和 `operation: "reset"` 的动作记录。使用上一节的 `GET /actions/{action_id}` 查询。成功记录中的 `result.restoration` 给出物理核验，`result.session`、`result.pid` 和 `result.reset_count` 分别标识会话、进程和本会话累计成功重置次数。已有机器人动作时提交返回 409。手动重置前可先查询 `/agent/health`，在当前 Agent 任务结束后再重置。

## 在线接口文档与错误处理

| 路径 | 格式及用途 |
| --- | --- |
| `GET /docs` | Swagger UI 的 HTML 页面。浏览器打开 `http://127.0.0.1:18765/docs` 可查看并试调接口 |
| `GET /openapi.json` | FastAPI 发布的 OpenAPI JSON 定义，包含当前路径、HTTP 方法和请求结构 |

```bash
curl --noproxy '*' -fsS 'http://127.0.0.1:18765/docs' -o stretch-api.html
```

```bash
curl --noproxy '*' -fsS 'http://127.0.0.1:18765/openapi.json' -o stretch-openapi.json
```

业务接口发生请求错误时，响应正文中的 `error` 会给出原因。用 `curl -i` 可以同时查看 HTTP 状态码和响应头。

| HTTP 状态码 | 含义及处理 |
| --- | --- |
| 200 / 202 | 查询成功 / 异步请求已受理。对已受理的任务或动作，按返回的 ID 查询终态 |
| 400 / 415 | 检查 JSON、必填字段和角度范围。发送 JSON 时使用 `Content-Type: application/json` |
| 404 | 检查路径、ID 和对应的查询接口。动作 ID 和任务 ID 分别由各自的提交接口返回 |
| 409 | 对应服务已有操作。机器人状态查 `/status`，Agent 任务查 `/agent/health` |
| 413 | 请求体过大。`/actions` 和 `/reset` 上限 8 KiB，`/tasks` 上限 32 KiB |
| 502 / 503 | 检查 Agent 进程、机器人就绪状态、相机首帧或错误正文。提交后若响应中断，先检查活动任务或动作，避免重复下发 |
