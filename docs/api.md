# Behavior 接口手册 · Linux / Bash

在运行 `behavior_runtime serve` 的 Linux 服务器上执行。下发自然语言任务、查执行结果、调整全景视角和重置场景使用中心 HTTP 端口，默认 **18080**。读取相机原图或单独调试机器人技能使用本机仿真端口，默认 **18765**。

- [任务控制台与局域网访问](web-console.md)
- [场景清单、启动、停止和切换](scenes.md)
- [准备与接口速查](#start)
- [提交任务、查看 DAG 和执行进度](#tasks)
- [查看场景、机器人和 WebRTC](#scene)
- [重置场景](#reset)
- [仿真调试、Stretch 与 Franka 动作](#sim)
- [高架交接场景](scenes.md#handoff) · [查询任务终态](scenes.md#snapshot)
- [常见问题](#errors)

<a id="start"></a>

## 1. 准备与接口速查

在同一个 Bash 终端执行。后续命令复用 `API` 和 `SIM`，用 `jq` 格式化 JSON、提取 ID。若服务未启动，先按[启动说明](../README.md#在-linux-服务器运行)加载场景。若在根目录 `.env` 修改了 `BEHAVIOR_PORT` 或启动时传入 `--port`，将下方 `API` 的端口改为生效值。

```bash
cd /home/yousatech/behavior
conda activate behavior
API=http://127.0.0.1:18080
SIM=http://127.0.0.1:18765
curl -fsS "$API/health" | jq .
```

当前服务器的 `.env` 设置了 `BEHAVIOR_HOST=0.0.0.0`，控制台和 API 在所有 IPv4 接口监听。服务器本机可用上面的回环地址，其他设备请使用服务器的实际地址，如 `API=http://10.192.48.203:18080`。启动时可用 `--host 127.0.0.1` 临时限制为本机。若绑定具体网卡地址，服务器本机也要将 `API` 改为该地址。

控制台和 API 无登录鉴权，任何能连接到该端口的用户都可以查看历史并控制仿真。浏览器写请求的 `Origin` 必须与 API 同源，普通 `curl` 无需添加该请求头。仿真调试接口仍只允许本机访问。

`ok=true` 表示中心 HTTP 服务可用。提交执行任务前查看 **`ready=true`**。加载期间看 `simulation_ready`，模型配置看 `planner_configured`、`agent_configured`，忙碌时看 `busy` 和 `active_task_id`。这些配置标记不会验证外部模型是否能正常推理。

若模型配置标记为 `false`，按[模型配置说明](../README.md#模型配置)检查仓库根目录 `.env` 中的 `PLANNER_*` 与 `VLM_*`。如果启动时指定了 `--env-file`，两组模型和[公共启动参数](../README.md#公共启动参数)都从该文件读取。同名进程环境变量优先于文件，修改后需重启服务。

| 中心接口                    | 用途                                 | 正常响应 |
| --------------------------- | ------------------------------------ | -------- |
| `GET /`、`GET /static/*`  | 任务控制台首页与静态资源             | 200      |
| `GET /health`             | 检查就绪状态和活动任务               | 200      |
| `POST /tasks`             | 提交一条指令，可选择仅规划           | 202      |
| `GET /tasks`              | 查询近期任务，可选 `details=true` 返回摘要 | 200      |
| `GET /tasks/{id}`         | 查看 DAG、节点状态和最终结果         | 200      |
| `GET /tasks/{id}/events`  | 分页查询调度、模型请求、工具调用和上报事件 | 200 |
| `POST /tasks/{id}/cancel` | 请求取消当前任务                     | 202      |
| `GET /scene`              | 查看物体位置、关系、机器人和场景会话 | 200      |
| `GET /scene/overview.jpg` | 读取当前会话的全景 JPEG              | 200      |
| `GET /robots`             | 查看各机器人的状态和活动子任务       | 200      |
| `GET /stream`             | 查询 WebRTC 地址和端口               | 200      |
| `PUT /viewer/camera`      | 调整全景相机                         | 202      |
| `POST /reset`             | 恢复场景和全部机器人                 | 202      |
| `GET /resets/{id}`        | 查看重置结果                         | 200      |

**HTTP 202 只表示已受理。** 提交后按返回的 ID 查询终态。新开终端时重新设置变量，可用 `GET /tasks` 找回任务 ID。

<a id="tasks"></a>

## 2. 提交任务、查看 DAG 和执行进度

### 2.1 提交指令 · POST /tasks

以下两个示例任选一个。一个场景同时只接受一条指令，指令内部可调度多台机器人并行执行。

| JSON 字段     | 类型         | 说明                                                                      |
| ------------- | ------------ | ------------------------------------------------------------------------- |
| `task`      | 字符串，必填 | 去掉首尾空白后为 1～4096 个字符。也可用 `instruction`，两个字段选一个   |
| `plan_only` | 布尔值，可选 | 默认 `false`，规划成功后立即执行。`true` 只调用中心模型生成并归档计划 |
| `pair_id` | 字符串，可选 | 离线配对标识，最长 128 个字符。不会发给模型 |
| `max_replans` | 整数，可选 | 默认 0，范围 0～3。无效提案修订和已确认执行失败后的中心重规划共用此预算 |
| `max_local_retries` | 整数，可选 | 默认 1，范围 0～5。每次派单内工具已知失败后允许 Agent 自主恢复的次数，仍受最大步数和超时约束 |

**规划并执行。** 以下指令适用于[双机示例场景](../configs/scenes/rs_int_dual.yaml)。成功后将本次运行 ID 保存在 `$ID`。

```bash
ID=$(curl -sS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"让两台机器人各自观察夹爪，最后由 robot_1 汇总两份结果。"}' \
  | jq -er '.id // error(tostring)') && echo "ID=$ID"
```

**仅规划。** 此示例也会生成一个新的 `ID`。如需执行，重新提交指令并设 `plan_only=false`，中心会重新生成计划。

```bash
ID=$(curl -sS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"将蓝桌上的易拉罐放入垃圾桶。","plan_only":true}' \
  | jq -er '.id // error(tostring)') && echo "ID=$ID"
```

**仅规划示例**　在协同装箱场景下，仅检查单件订单的规划并允许一次修订。删除 `plan_only` 后会触发实际执行。

```bash
ID=$(curl -fsS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"收集高架上的饮用水，将它装入蓝色周转箱，再把整箱搬到出货台。","plan_only":true,"max_replans":1,"max_local_retries":1,"pair_id":"p001"}' | jq -er .id)
curl -fsS "$API/tasks/$ID" | jq '{status,plans,plan_version,budget,recoveries,timing,previous_tasks}'
```

`plans` 记录所有提案及校验结果。发现物体 ID 漏标、错配、未知或未按格式标注时，`plans[].warnings` 会列出警告，仍允许派单，不消耗重规划次数。没有警告时可省略该字段。`plan` 和 `tasks` 对应当前通过的图，`previous_tasks` 保留先前版本的节点结果。每次派单有独立 `task_id`。`timing.total_ms` 采用控制器单调时钟，`planning_ms` 从受理到第一次实际下发，`execution_ms` 从第一次下发到终止并归档终态。没有派发时只有总耗时。详情见[规划协议](../central_planner/README.md)与[任务终态快照](scenes.md#snapshot)。

受理响应包含 `id`、`status`、`plan_only`、`started_at`，响应头 `Location` 指向 `/tasks/{id}`。若没有打印 ID，先检查报错和近期任务。连接中断时不要直接重复提交，以免重复执行。

### 2.2 近期任务与详情 · `GET /tasks`、`GET /tasks/{id}`

默认每条记录只含 `id`、`started_at` 和 `status`。加 `details=true` 后，额外返回 `instruction`、`scene_id`、`plan_only`、`ended_at` 和 `summary`。任务初始化期间部分字段可能为 `null`。查询更早的记录时可直接使用完整任务 ID。

```bash
# 最近 10 次运行。limit 默认 20，范围 1～200
curl -fsS "$API/tasks?limit=10" | jq '.runs'

# 最近 200 条任务的摘要，与控制台历史列表使用同一接口
curl -fsS "$API/tasks?details=true&limit=200" | jq '.runs'

# 查看完整响应，包括本次指令、计划、各节点执行结果
curl -fsS "$API/tasks/$ID" | jq .

# 单独查看 DAG。规划完成前 plan 可能为 null
curl -fsS "$API/tasks/$ID" | jq '.plan.tasks'

# 查看每次规划的校验结果和物体标注警告
curl -fsS "$API/tasks/$ID" | jq '.plans[] | {attempt, valid, warnings: (.warnings // [])}'

# 查看各节点的机器人、上报摘要和失败原因
curl -fsS "$API/tasks/$ID" | jq '.tasks | to_entries[] |
  {node_id: .key, robot_id: .value.robot_id, task_id: .value.task_id,
   status: .value.status, summary: .value.summary, failure_reason: .value.failure_reason}'
```

`plan` 只包含 `tasks` 数组。每个子任务有四个字段。`id` 是节点名，`robot_id` 指定执行者，`description` 说明子任务目标，`depends_on` 是直接前驱节点名数组。提示词要求模型在描述中每次提到物体或台面时都附场景 ID，例如“确认蓝桌（blue_table）上的易拉罐（can）是否直立”。派发时机器人读取描述和直接前驱结果摘要。节点不再单独传环境上下文。

顶层 `tasks` 按节点名索引运行结果，`task_id` 用于上报和轨迹关联。查询、取消整条指令始终使用 **提交时的 `$ID`**。

<a id="model-usage"></a>

**查看调用步数与 Token 汇总**　`GET /tasks/{id}` 和 `records/runs/$ID/result.json` 使用相同的 `model_usage` 结构。中心规划的用量只计入全任务合计和规划器小计。

```bash
# planner 为中心规划，agent 为机器人执行合计，robots 按机器人分组，total 包含规划和执行
curl -fsS "$API/tasks/$ID" | jq '.model_usage'

# 同一台机器人执行多个节点时，可按节点逐一核对
curl -fsS "$API/tasks/$ID" | jq '.tasks | to_entries[] |
  {node: .key, robot_id: .value.robot_id, task_id: .value.task_id, usage: .value.model_usage}'

# 离线查看 robot_1 的统计及每个已归档的子任务
jq '.model_usage.robots["robot_1"]' "records/runs/$ID/result.json"
for file in "records/runs/$ID/tasks/"*/result.json; do
  if [ -f "$file" ]; then jq '{task_id,robot_id,model_usage}' "$file"; fi
done
```

`model_usage.planner`、`model_usage.agent`、`model_usage.robots[robot_id]` 和 `model_usage.total` 使用下表中的统计字段。单个节点的 `tasks[节点名].model_usage` 也保存在 `records/runs/$ID/tasks/<task_id>/result.json` 的 `model_usage` 中。

| 字段 | 统计口径 |
| --- | --- |
| `calls`、`failed_calls` | 实际发起的模型请求总步数及其中失败的次数。总步数包括生成最终上报的请求、失败请求和取消前已发起的请求。一次模型决策可能不执行物理动作，工具调用次数应另查事件 |
| `duration_ms` | 请求耗时累加值，单位毫秒。并行请求的计时有重叠，合计可能超过任务实际用时 |
| `prompt_tokens`、`completion_tokens`、`total_tokens` | 输入、输出和总 Token 数。每次请求优先取服务商的总数，若缺失且输入和输出均已知，则取两者之和 |
| `reasoning_tokens`、`cache_hit_tokens` | 思考 Token 属于输出，缓存命中 Token 属于输入，两者都不再加到总数中 |
| `missing_usage_calls` | 缺少总 Token 数且无法从输入和输出推算的请求次数。大于零时，已知总量只覆盖部分请求 |
| `usage_complete`、`complete_total_tokens` | 用量完整性与可用于比较的总量。缺失时后者为 `null`，`total_tokens` 仍保留已知小计 |
| `coverage`、`missing_reasons` | 有总用量的调用占比及缺失原因。没有调用时覆盖率为空。按 `call_id` 去重 |

各用量字段只累加有数据的请求。若已有请求但某字段始终缺失，该字段为 `null`。零次调用时 `total_tokens` 为 `0`。仅规划的任务可只查 `.model_usage.planner`，每次请求的详细信息见[模型调用事件](#model-result)。

### 2.3 持续跟踪到终态

```bash
while [ -n "$ID" ]; do
  result=$(curl -fsS "$API/tasks/$ID") || break
  jq '{status,summary,error}' <<<"$result"
  case "$(jq -r '.status' <<<"$result")" in
    planning|running|cancelling) sleep 2 ;;
    *) break ;;
  esac
done
```

| 运行状态                                    | 含义                                                       |
| ------------------------------------------- | ---------------------------------------------------------- |
| `planning` / `running` / `cancelling` | 规划中 / 执行中 / 正在停止                                 |
| `planned`                                 | 仅规划完成，未派发机器人                                   |
| `succeeded`                               | 所有子任务均已有效上报成功，物理结果可查终态快照                                               |
| `unconfirmed` | 缺少目标证据，后继不会执行。节点 `unknown` 另表示动作结果不明，需检查 `/health` 并重置 |
| `failed`                                  | 规划或执行失败。查看 `error` 和节点的 `failure_reason` |
| `cancelled` / `interrupted`             | 已取消 / 控制进程中断后恢复了记录                          |

顶层 `summary` 统计各状态的节点数量，文字结果在各节点的 `summary` 中。节点失败会停止派发，未执行节点标为 `skipped`，默认不重规划。若显式配置了预算，可在确认失败且会话可用时重新生成剩余任务。证据不足、动作状态不明或用户取消均不会自动重试。`Ctrl+C` 只停止本地轮询。

### 2.4 查询事件 · `GET /tasks/{id}/events`

`after` 默认为 0，只返回 `seq > after` 的事件。`limit` 默认 100，范围 1～1000。连续执行下方第二段命令可获取增量事件。

```bash
AFTER=0
```

```bash
if page=$(curl -fsS "$API/tasks/$ID/events?after=$AFTER&limit=100"); then
  jq '.events[]' <<<"$page"
  AFTER=$(jq -r --argjson prev "$AFTER" '.events[-1].seq // $prev' <<<"$page")
fi
```

默认归档路径为 `records/runs/$ID/`。计划见 `planning/dag.json`，最终结果见 `result.json`。执行过物理动作的节点可在 `tasks/<task_id>/simulation/trajectory.jsonl` 查看轨迹。

<a id="model-result"></a>

**查询模型耗时与用量**　用任务 ID 查询 `model_result` 事件。以下命令筛选前 1000 条事件，更多记录可按上文的 `after` 继续分页。

```bash
curl -fsS "$API/tasks/$ID/events?limit=1000" |
  jq '.events[] | select(.event == "model_result") |
    {component,model,robot_id,task_id,step,status,thinking,duration_ms,
     prompt_tokens,completion_tokens,total_tokens,reasoning_tokens,cache_hit_tokens}'
```

- `component=planner` 表示中心规划请求，`component=agent` 表示机器人决策请求。后者可用 `robot_id`、`task_id` 和 `step` 定位到某个子任务的某一轮。
- `model` 为模型名，`duration_ms` 为该次请求耗时（毫秒）。`status` 的 `succeeded` 或 `failed` 只表示是否收到了带有模型候选结果的响应。DAG 校验、工具执行和最终任务结果请查 `GET /tasks/{id}`。
- `thinking` 按请求实际发送的参数记录。显式关闭或开启时分别为 `disabled`、`enabled`。未发送思考开关时为 `auto`，包括未识别的模型。此时由服务商决定是否思考。
- `total_tokens` 优先取服务商返回值，缺失时用 `prompt_tokens` 加 `completion_tokens`。若缺少输入或输出且服务商未给出总数，则总量未知。其余可选用量字段及统计口径见[调用步数与 Token 汇总](#model-usage)。

**高架接力示例**  先确认 `GET /health` 的 `scene_id` 为 `high_shelf_transfer`，水瓶在高架上。下面的指令会真实执行。

```bash
ID=$(curl -fsS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"将高架上的水瓶放到目的桌。"}' | jq -er .id)
curl -fsS "$API/tasks/$ID" | jq '{id,status,plan,tasks,error}'
curl -fsS "$API/tasks/$ID" | jq '.plan.tasks[]? | {id,robot_id,description,depends_on}'
curl -fsS "$API/scene" | jq '.objects[] | select(.id=="water_bottle") | {on,held_by,aabb_center_m}'
```

中心按机器人上报推进任务。可从 `/scene` 查看物体实时位置、支撑关系和持有者。完成后可查[任务终态快照](scenes.md#snapshot)，核对该次任务结束时的物体关系。

### 2.5 取消任务 · `POST /tasks/{id}/cancel`

只在希望终止当前任务时执行。取消会停止后续派发并通知正在执行的机器人。收到 `cancelling` 后继续查询，直到任务进入终态。

```bash
curl -sS -X POST "$API/tasks/$ID/cancel" | jq .
curl -fsS "$API/tasks/$ID" | jq '{status,summary,error}'
```

<a id="scene"></a>

## 3. 查看场景、机器人和 WebRTC

```bash
# 完整场景快照及当前会话
curl -fsS "$API/scene" | jq .

# 当前场景说明、初始视角和最近一次调整结果
curl -fsS "$API/scene" | jq '{scene_id,description,default_viewer,viewer}'

# 哪些物体在桌面、容器或机器人夹爪中
curl -fsS "$API/scene" | jq '.objects[] | {id,name,position_m,on,inside,held_by}'

# 全部机器人，或只查一台
curl -fsS "$API/robots" | jq .
curl -fsS "$API/robots" | jq '.robot_1 | {position_m,yaw_rad,busy,agent_task_id,active_action_id}'

# Isaac Sim WebRTC Streaming Client 连接参数
curl -fsS "$API/stream" | jq '{server,signal_port,signal_transport,media_port,media_transport,extension_enabled}'
```

`position_m` 是实时世界坐标，单位为米。`agent_task_id` 对应当前 DAG 子任务，`active_action_id` 对应当前物理动作。Agent 思考时可能有子任务但没有物理动作。

### 全景快照 · GET /scene/overview.jpg

返回当前仿真会话最近生成的一帧 JPEG，响应包含 `Cache-Control: no-store`。接口不接受历史会话或文件路径选择。尚未生成全景图时返回 404，仿真未就绪或会话不匹配时返回 503。连续视频请使用 Isaac Sim WebRTC Streaming Client。

```bash
FRAME_DIR=$(mktemp -d)
curl -fsS "$API/scene/overview.jpg" -o "$FRAME_DIR/overview.jpg" && echo "$FRAME_DIR/overview.jpg"
```

### 调整全景相机 · PUT /viewer/camera

`camera_eye` 和 `camera_target` 是必填的三维世界坐标，不能重合。`focal_length_mm` 为正数，默认 12.5。下例使用双机场景的全景视角，只影响观察画面，不改变机器人头部或腕部相机。

```bash
curl -sS -X PUT "$API/viewer/camera" -H 'Content-Type: application/json' \
  -d '{"camera_eye":[0.26,0.83,2.05],"camera_target":[0.26,-0.26,0.42],"focal_length_mm":7.4}' | jq .
curl -fsS "$API/scene" | jq '.viewer'
```

核对 `viewer.id` 与返回的请求 ID，等待 `viewer.status` 变为 `succeeded`。此处只保留最近一次调整。`GET /scene` 的 `default_viewer` 包含场景初始视角和补齐的默认参数，可直接作为请求体恢复视角。要在下次启动时保留视角，修改场景 YAML 中的 `stream`。

<a id="reset"></a>

## 4. 重置场景

**重置会恢复全部机器人和物体的初始状态。** 先确认没有任务或动作在执行，历史任务仍可查询。重置使用独立的 `RESET_ID`。

```bash
RESET_ID=$(curl -sS -X POST "$API/reset" | jq -er '.id // error(tostring)') &&
  echo "RESET_ID=$RESET_ID"
```

```bash
curl -fsS "$API/resets/$RESET_ID" | jq '{status,result,error}'
curl -fsS "$API/health" | jq '{ready,busy,requires_reset,detail}'
```

`queued` 和 `running` 表示重置未结束。等待 `succeeded` 并确认服务重新就绪。若为 `failed`，检查 `result.restoration.checkpoints` 和 `error`。

<a id="sim"></a>

## 5. 仿真调试接口 · 18765

此端口只接受本机请求。路径不要加尾斜杠或查询参数。**手动动作会直接改变仿真状态，请勿与中心下发的任务混用。** 日常任务取消、重置和调视角优先使用中心 API。

### 5.1 场景、机器人和相机

用 `GET /scene/state` 确认机器人 ID。要调试第二台机器人，把 `RID` 改成 `robot_2` 后重新设置 `ROBOT`。

```bash
RID=robot_1
ROBOT="$SIM/robots/$RID"
curl -fsS "$SIM/health" | jq .
curl -fsS "$SIM/scene/state" | jq '{scene_id,session,tick,reset_count,robots}'
curl -fsS "$ROBOT/status" | jq .
curl -fsS "$ROBOT/pose" | jq .
```

`GET /robots/{rid}/cameras/{name}` 返回 JPEG，`name` 可取 `head` 或 `wrist`。以下命令将两张图片保存到新建的临时目录。响应头 `X-Sample-Id` 和 `X-Captured-At` 记录帧序号和采集时间。

```bash
FRAMES=$(mktemp -d)
curl -fsS -D - "$ROBOT/cameras/head" -o "$FRAMES/head.jpg"
curl -fsS -D - "$ROBOT/cameras/wrist" -o "$FRAMES/wrist.jpg"
echo "$FRAMES"
```

### 5.2 提交、查询与取消单个动作

`POST /robots/{rid}/actions` 每次接收一个技能。以下动作会让机器人转头看向夹爪。手动调试时省略 `context`，从响应的顶层 `id` 提取动作 ID。

```bash
ACTION_ID=$(curl -sS "$ROBOT/actions" -H 'Content-Type: application/json' \
  -d '{"skill":"look_at_gripper"}' | jq -er '.id // error(tostring)') &&
  echo "ACTION_ID=$ACTION_ID"
```

```bash
# 查询时保持 ROBOT 与提交时一致
curl -fsS "$ROBOT/actions/$ACTION_ID" | jq '{status,request,result,error}'
```

动作可能处于 `queued`、`running` 或 `cancelling`，终态为 `succeeded`、`failed`、`timed_out` 或 `cancelled`。如需取消**刚才手动提交且还没完成**的动作，执行下方命令并复查动作状态。

```bash
curl -sS -X POST "$ROBOT/actions/$ACTION_ID/cancel" | jq .
```

### 5.3 Stretch 动作请求体

将下列 JSON 之一替换到 `POST /robots/{rid}/actions` 示例的 `-d` 中。物体 ID 和目标角色取自当前场景。示例使用 [Stretch 技能配置](../configs/robot_types/stretch/skills.yaml) 和双机布局。

| 动作     | JSON 请求体                                                           | 说明                           |
| -------- | --------------------------------------------------------------------- | ------------------------------ |
| 朝向夹爪 | `{"skill":"look_at_gripper"}`                                       | 转动头部相机                   |
| 指定视角 | `{"skill":"look","pan_deg":0,"tilt_deg":-30}`                       | 绝对角度，至少指定一个轴       |
| 直行     | `{"skill":"move_base","distance_m":0.1}`                            | 绝对值 0.10～0.20 米，负值后退 |
| 旋转     | `{"skill":"rotate_base","angle_deg":-10}`                           | 绝对值 5～30 度，负值右转      |
| 导航     | `{"skill":"navigate","target":"blue_table"}`                        | 目标需为导航工位               |
| 抓取     | `{"skill":"pick","target":"can"}`                                   | 夹爪空闲，目标已对齐           |
| 放到台面 | `{"skill":"place_on","object":"can","target":"brown_table"}`        | 已持有易拉罐并抵达棕桌         |
| 放入容器 | `{"skill":"place_in","object":"water_bottle","target":"trash_bin"}` | 已持有水瓶并抵达垃圾桶         |
| 松爪     | `{"skill":"release"}`                                               | 在当前位置松开夹爪             |

`observe` 和 `get_robot_pose` 是 Agent 读取相机和位姿的工具，对应 5.1 的 GET 请求。`report_task_result` 由 Agent 在进程内调用，没有单独的 HTTP 接口。

### 5.4 Franka 腕部相机与机械臂动作

在高架场景中，`franka_1` 仅有 `wrist` 相机，`stretch_1` 有 `head` 和 `wrist` 两路。以下直接操作用于空闲时的技能调试，会绕开中心调度。发送下一条指令前应先查到上一条 `succeeded`。

```bash
ARM="$SIM/robots/franka_1"
curl -fsS "$ARM/cameras/wrist" -o /tmp/franka-wrist.jpg
ACTION=$(curl -fsS "$ARM/actions" -H 'Content-Type: application/json' \
  -d '{"skill":"get_gripper_state"}' | jq -er .id)
curl -fsS "$ARM/actions/$ACTION" | jq '{status,feedback:.result.api_result,error}'
```

| 操作 | POST 请求体 |
|---|---|
| 查看高架 | `{"skill":"look_at","target":"high_shelf"}` |
| 读取夹持和撤离状态 | `{"skill":"get_gripper_state"}` |
| 从高架侧向取瓶 | `{"skill":"pick","target":"water_bottle"}` |
| 放稳、松爪并撤回 | `{"skill":"place_on","object":"water_bottle","target":"handoff_table"}` |
| 仅撤回空爪 | `{"skill":"retract"}` |
| 原地松爪 | `{"skill":"release"}` |

### 5.5 直接调整仿真视角与重置

仅在独立调试仿真时使用。两组命令与中心接口作用于同一个世界，无需重复执行。

```bash
curl -sS -X PUT "$SIM/viewer/camera" -H 'Content-Type: application/json' \
  -d '{"camera_eye":[0.26,0.83,2.05],"camera_target":[0.26,-0.26,0.42],"focal_length_mm":7.4}' | jq .
curl -fsS "$SIM/scene/state" | jq '.viewer'
```

**以下命令会重置整个仿真。** 在 18765 上，全场重置结果通过 `/actions/{id}` 查询，单机动作结果通过 `/robots/{rid}/actions/{id}` 查询。

```bash
SIM_RESET_ID=$(curl -sS -X POST "$SIM/reset" | jq -er '.id // error(tostring)') &&
  curl -fsS "$SIM/actions/$SIM_RESET_ID" | jq '{status,result,error}'
```

<a id="errors"></a>

## 6. 常见问题

| 现象                                        | 检查方法                                                                                                            |
| ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `curl: (7)`                               | 先用 `bash behavior.sh status` 查看进程，用 `ss -lnt '( sport = :18080 or sport = :18765 )'` 检查监听端口       |
| 400 / 415 / 422                             | 检查 JSON、`Content-Type: application/json`、字段类型和技能参数。布尔值用 `true` 或 `false`，不加引号         |
| 403                                         | 浏览器写请求需与控制台使用相同协议、主机和端口 |
| 404                                         | 核对端口和 ID 类型，确认机器人存在。仿真动作与重置记录只在当前会话内短期保留                                        |
| 409                                         | 查 `/health` 和 `/robots`。场景忙碌、资源冲突或取消已结束的任务都可能返回冲突                                   |
| 503                                         | 检查场景加载、会话、配置摘要及模型配置。查看 `runtime/behavior.log` 和 `records/sessions/<session>/console.log` |
| 节点 `unknown` 或 `requires_reset=true` | 动作结果未确认，先查任务事件和机器人状态，确认停止后通过中心重置场景                                                |

排查错误时用 `curl -i -sS` 查看 HTTP 状态码和响应正文。中心通常用 `detail` 返回原因，仿真接口通常用 `error`。以下命令可查看两个服务的 OpenAPI 路由清单，控制台首页和静态资源不在清单中。

```bash
for BASE in "$API" "$SIM"; do
  echo "$BASE"
  curl -fsS "$BASE/openapi.json" | jq -r '.paths | to_entries[] |
    .key as $path | .value | keys[] | "\(ascii_upcase) \($path)"'
done
```

对应源码见[中心 API](../behavior_runtime/api.py)和[仿真 API](../behavior_runtime/sim/fleet.py)。
