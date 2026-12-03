# Stretch HTTP 接口手册

在仿真服务器的 **Bash** 终端执行示例。机器人、双摄和 VLM Agent 的 HTTP 地址均为 `http://127.0.0.1:18765`。下列 `curl` 可以单独复制执行。每次提交后保存返回的 ID。自然语言任务使用任务 ID 查询，手动技能和重置使用动作 ID 查询。

| 想做什么                           | 接口                                                                                  |
| ---------------------------------- | ------------------------------------------------------------------------------------- |
| 让机器人执行一段自然语言指令       | `POST /tasks`、`GET /tasks/{task_id}`                                             |
| 取消正在执行的自然语言任务         | `POST /tasks/{task_id}/cancel`                                                      |
| 查看模型配置和当前任务             | `GET /agent/health`                                                                 |
| 查看仿真就绪状态、当前动作或会话   | `GET /health`、`GET /status`                                                      |
| 列出场景物品，读取底盘坐标         | `GET /scene/objects`、`GET /robot/pose`                                           |
| 获取头部、腕部画面                 | `GET /cameras/head`、`GET /cameras/wrist`                                         |
| 手动执行、查询或取消一个机器人技能 | `POST /actions`、`GET /actions/{action_id}`、`POST /actions/{action_id}/cancel` |
| 恢复当前场景的启动状态             | `POST /reset`，通过 `GET /actions/{action_id}` 查询结果                           |

## 自然语言任务

### `POST /tasks` · 下发任务

将中文或其他自然语言描述放在 JSON 字符串 `task` 中。服务受理后返回 **HTTP 202**，正文含 `id`、`status`、`created_at`、`message_log`。响应头 `Location` 指向本任务的查询路径。一个任务可以包含多次观察和技能调用。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/tasks' \
  -H 'Content-Type: application/json' \
  -d '{"task":"看看蓝色桌上有什么，并说明你依据的是头部还是腕部画面。"}' -w '\n'
```

同一时间只受理一个 Agent 任务。已有任务排队、运行或正在取消时返回 409，可先查看 `GET /agent/health` 的 `active_task_id`。任务描述为空、类型不对或有额外字段时返回 400。Agent 未启动或模型配置未填完整时可能返回 503。

### `GET /tasks/{task_id}` · 查询任务结果和轨迹

一起复制下面两行，按提示粘贴提交任务返回的 `id`（不含引号）。任务运行中也可以执行这条命令，稍后再查同一 ID 即可看到新增步骤。

```bash
read -r -p '请粘贴任务 ID 并回车：' task_id &&
  curl --noproxy '*' -sS "http://127.0.0.1:18765/tasks/$task_id" -w '\n'
```

| 返回字段                                     | 含义                                                                                                                                                                                                   |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `status`                                   | `queued` 排队中，`running` 执行中，`cancelling` 正在取消。终态为 `succeeded`（模型已给出答复）、`incomplete`（如超时或动作结果未知）、`failed`（如模型请求失败）或 `cancelled`（已取消） |
| `task`、`answer`、`error`              | 原始任务、Agent 最终答复和错误信息                                                                                                                                                                     |
| `created_at`、`started_at`、`ended_at` | 任务受理、开始和结束的 UTC 时间                                                                                                                                                                        |
| `steps`                                    | 按时间排列的观测、模型调用、工具调用和工具结果。物理动作结果中的 `action_id` 可用于查询该动作                                                                                                        |
| `message_log`                              | 消息文件相对于任务归档根目录的路径。默认根目录为项目下的 `records/tasks/`。同次任务的原图在 `<任务ID>/images/`，历史任务可能返回 `null`                                                          |

任务 ID 格式错误或不存在时返回 404。查询已结束的任务仍返回 HTTP 200。正文的 `status` 描述 Agent 运行状态，`answer` 保存模型的答复。用户目标是否实现可结合消息、机载图像和动作记录独立复核。归档结构、双摄消息和录像方法见[Agent 使用指南](AGENT_GUIDE.md)。

### `POST /tasks/{task_id}/cancel` · 取消任务

在 Bash 中一起复制下面两行，按提示粘贴 `POST /tasks` 返回的任务 ID 并回车。请求无需正文。

```bash
read -r -p '请粘贴任务 ID 并回车：' task_id &&
  curl --noproxy '*' -sS -X POST "http://127.0.0.1:18765/tasks/$task_id/cancel" -w '\n'
```

返回的 `status` 为 `cancelling`（HTTP 202）时，Agent 已接收请求。它会结束对当前模型回复的等待，停止下发新技能，并按动作 ID 请求停止本任务正在执行的技能。用上面的任务查询命令查看终态。正常取消后状态为 `cancelled`。如果动作结果无法确认，或 Agent 在取消途中重启，任务以 `incomplete` 结束，原因见 `error`。已执行的移动与抓放会保留在场景里，任务已有的消息、图像和动作记录仍可查看。

对已取消的任务重复调用会返回 `cancelled`（HTTP 200）。已经以其他状态结束的任务返回 409，未知 ID 返回 404。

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

`objects` 包含当前注册的非机器人物体，也包括地板、墙体等环境对象。每项有对象 `id`、类别 `category`、颜色标签 `color`、是否可作为技能目标的 `skill_target`、世界位置 `position_m`、四元数 `orientation_xyzw` 和轴对齐包围盒 `aabb_m`。包围盒以米为单位，含 `min`、`max`，纯显示对象的值为 `null`。蓝桌和棕桌的颜色标签分别为 `blue` 和 `brown`，其他物体可能没有颜色标签。

以下命令用 `jq` 筛出可作为技能参数的对象。

```bash
curl --noproxy '*' -fsS 'http://127.0.0.1:18765/scene/objects' |
  jq '.objects[] | select(.skill_target) | {id, category, color, position_m}'
```

五个对象的技能角色和初始位置如下。`skill_target` 表示该对象可用于至少一种技能，具体参数按下表选择。

| 技能角色                                           | 对象 ID                         | 初始摆位     |
| -------------------------------------------------- | ------------------------------- | ------------ |
| 可抓取，可作为放置动作的 `object`                | `can`（易拉罐）               | 蓝桌上       |
| 可抓取，可作为放置动作的 `object`                | `water_bottle`（水瓶）        | 棕桌上       |
| `navigate.target` 工位、`place_on.target` 台面 | `blue_table`、`brown_table` | 两张固定矮桌 |
| `navigate.target` 工位、`place_in.target` 容器 | `trash_bin`                   | 桌旁的垃圾桶 |

已有请求中的 `source_table` 和 `target_table` 是兼容别名，分别指向蓝桌和棕桌。新请求使用表中的规范 ID。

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

**从头部看夹爪 `look_at_gripper`。** 将头部云台转到绝对角度 `pan_deg=-90`、`tilt_deg=-65`（向右 90°、向下 65°）。在当前仿真标定姿态下，HEAD 能同时看到掌部和两个指尖，夹持区域接近画面中央。调用时只填技能名，适合用 HEAD 查看夹爪与手边工作区。机械臂伸出、抬高或遇到遮挡时，夹爪在画面中的位置和可见范围会变化。抓取前仍用最新的 WRIST 画面判断物体是否居中。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"look_at_gripper"}' -w '\n'
```

用返回的动作 ID 查询 `GET /actions/{action_id}`，等 `status` 为 `succeeded` 后再取头部画面。下面的命令会打印 `X-Captured-At`，并将 JPEG 保存到当前目录。若采集时间早于或等于动作的 `ended_at`，再次执行取图命令即可刷新图像。

```bash
curl --noproxy '*' -fsS -D - 'http://127.0.0.1:18765/cameras/head' -o stretch-gripper-head.jpg
```

**导航 `navigate`。** `target` 指定的三个固定工位为 `blue_table`（蓝桌）、`brown_table`（棕桌）和 `trash_bin`（垃圾桶）。物体 ID `can`、`water_bottle` 或世界坐标数组都会返回 HTTP 400。下例前往棕桌，适用于观察到水瓶在棕桌上的情况。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"navigate","target":"brown_table"}' -w '\n'
```

到达工位后，根据新的腕部画面判断是否需要用 `move_base` 或 `rotate_base` 微调，再用物体 ID 调用 `pick`。

**底盘前进或后退 `move_base`。** `distance_m` 是沿动作开始时车头方向的相对位移，单位为米。单次距离的绝对值为 0.10–0.20 米（含边界）。正值前进，负值后退。前进 10 厘米的命令如下。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"move_base","distance_m":0.10}' -w '\n'
```

后退 10 厘米。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"move_base","distance_m":-0.10}' -w '\n'
```

**底盘原地左转或右转 `rotate_base`。** `angle_deg` 是相对动作开始时车身朝向的转角，单位为度。单次转角的绝对值为 5–30 度（含边界）。正值左转，负值右转。左转 5 度的命令如下。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"rotate_base","angle_deg":5}' -w '\n'
```

右转 5 度。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"rotate_base","angle_deg":-5}' -w '\n'
```

上面的命令每次选择一个执行。根据返回的动作 ID 查询 `GET /actions/{action_id}`，等到终态后再提交下一个。成功时，`result.api_result.actual_distance_m` 或 `result.api_result.actual_angle_deg` 为带符号的实测位移或转角。`result.api_result.base_xy_yaw` 给出结束时的世界位姿 `[x, y, yaw]`，位置用米，航向用弧度。较远目标先用 `navigate` 接近，再按车身朝向微调。相机可以随头部转动，单纯调整视野请用 `look`。

当前控制器以直行距离误差不超过 3 毫米、转角误差不超过 0.5 度作为对应动作的到位条件，并在底盘停稳后返回结果。原地转动时也可能有少量地面滑移；需要精确对齐时，结合实测位姿和新画面判断下一步。

**抓取 `pick`。** 靠近目标后，将 `target` 设为 `can` 或 `water_bottle`。下例抓取水瓶。

如果闭爪后确认手中为空，机器人会抬离抓取点，收回四节伸缩臂，再张开夹爪。整个撤回过程属于本次 `pick`，动作结束后仍返回 `failed`。`error.message` 会说明空爪已收回，或撤回在哪一步受阻。如果夹住了其他物体，会保留夹持并报告失败。再次抓取前，请用新的腕部画面重新对齐。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"pick","target":"water_bottle"}' -w '\n'
```

**放到表面 `place_on`。** `object` 填已抓住的物体，`target` 填目标台面。机器人持有水瓶且到达蓝桌旁时，可执行下面的放置动作。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"place_on","object":"water_bottle","target":"blue_table"}' -w '\n'
```

**放入容器 `place_in`。** `object` 填已抓住的物体，`target` 填容器。机器人持有水瓶且到达垃圾桶旁时，可执行下面的投放动作。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"place_in","object":"water_bottle","target":"trash_bin"}' -w '\n'
```

**原地松爪 `release`。** 在当前位置打开夹爪。如已夹住物体，松开后物体会在此处落下。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/actions' \
  -H 'Content-Type: application/json' -d '{"skill":"release"}' -w '\n'
```

手动搬运时，每一步先等上一步的动作 ID 返回 `succeeded`。例如，观察到水瓶在棕桌上时，先 `navigate(brown_table)`，从腕部画面确认水瓶对齐后 `pick(water_bottle)`，再 `navigate(trash_bin)` 并执行 `place_in(water_bottle, trash_bin)`。也可以把完整目标作为一条自然语言任务提交给 Agent。

### `GET /actions/{action_id}` · 查询技能或重置的结果

一起复制下面两行，输入 `POST /actions` 或 `POST /reset` 返回的动作 ID。

```bash
read -r -p '请粘贴动作 ID 并回车：' action_id &&
  curl --noproxy '*' -sS "http://127.0.0.1:18765/actions/$action_id" -w '\n'
```

响应含 `id`、`request`、`operation`、`status`、`result`、`error`，以及提交、开始和结束时间。`queued`、`running` 和 `cancelling` 表示尚未结束，终态为 `succeeded`、`failed`、`timed_out` 或 `cancelled`。可用 `result.skill_id` 对照仿真日志中的同次技能事件。当前机器人进程保留最近 128 条动作记录。未知、已淘汰或上一会话的动作 ID 返回 404。Agent 已归档任务的结果和步骤可继续通过任务接口查询。

### `POST /actions/{action_id}/cancel` · 取消一次技能

手动提交技能后，可用该次动作 ID 停止这一个技能。要结束整个 Agent 任务，请使用前面的任务取消接口。

```bash
read -r -p '请粘贴动作 ID 并回车：' action_id &&
  curl --noproxy '*' -sS -X POST "http://127.0.0.1:18765/actions/$action_id/cancel" -w '\n'
```

排队中的技能可以直接取消（HTTP 200）。运行中的技能进入 `cancelling`（HTTP 202），可通过原动作查询接口查看终态。重复取消已取消的技能返回 200。场景重置或以其他状态结束的技能返回 409，未知动作 ID 返回 404。

## 场景重置

### `POST /reset` · 恢复启动时的机器人和场景

在当前仿真会话内恢复启动快照。成功后，底盘回到起始位姿，伸缩臂收回，夹爪张开，易拉罐回到蓝桌，水瓶回到棕桌，头部恢复启动视角。下面的命令发送一次空请求。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/reset' -w '\n'
```

返回 **HTTP 202** 和 `operation: "reset"` 的动作记录。使用上一节的 `GET /actions/{action_id}` 查询。成功记录中的 `result.restoration` 给出物理核验，`result.session`、`result.pid` 和 `result.reset_count` 分别标识会话、进程和本会话累计成功重置次数。已有机器人动作时提交返回 409。手动重置前可先查询 `/agent/health`，在当前 Agent 任务结束后再重置。

## 在线接口文档与错误处理

| 路径                  | 格式及用途                                                                           |
| --------------------- | ------------------------------------------------------------------------------------ |
| `GET /docs`         | Swagger UI 的 HTML 页面。浏览器打开 `http://127.0.0.1:18765/docs` 可查看并试调接口 |
| `GET /openapi.json` | FastAPI 发布的 OpenAPI JSON 定义，包含当前路径、HTTP 方法和请求结构                  |

```bash
curl --noproxy '*' -fsS 'http://127.0.0.1:18765/docs' -o stretch-api.html
```

```bash
curl --noproxy '*' -fsS 'http://127.0.0.1:18765/openapi.json' -o stretch-openapi.json
```

业务接口发生请求错误时，响应正文中的 `error` 会给出原因。用 `curl -i` 可以同时查看 HTTP 状态码和响应头。

| HTTP 状态码 | 含义及处理                                                                                                         |
| ----------- | ------------------------------------------------------------------------------------------------------------------ |
| 200 / 202   | 查询成功 / 异步请求已受理。对已受理的任务或动作，按返回的 ID 查询终态                                              |
| 400 / 415   | 检查 JSON、必填字段和角度范围。发送 JSON 时使用 `Content-Type: application/json`                                 |
| 404         | 检查路径、ID 和对应的查询接口。动作 ID 和任务 ID 分别由各自的提交接口返回                                          |
| 409         | 提交时已有操作，或请求取消的任务或动作已经以其他状态结束。机器人状态查 `/status`，Agent 任务查 `/agent/health` |
| 413         | 请求体过大。`/actions` 和 `/reset` 上限 8 KiB，`/tasks` 上限 32 KiB                                          |
| 502 / 503   | 检查 Agent 进程、机器人就绪状态、相机首帧或错误正文。提交后若响应中断，先检查活动任务或动作，避免重复下发          |
