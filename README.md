# Behavior 多机器人规划与仿真

在浏览器使用[任务控制台](docs/web-console.md)下发指令、跟踪任务图、查看机器人动作和仿真画面。查找场景、物体和机器人，或在 Linux 服务器上启动、停止及切换场景，请看[仿真场景手册](docs/scenes.md)。命令行调用请看 [API 手册](docs/api.md)。

从仓库根目录启动。一个控制进程提供 FastAPI、中心规划器和每台机器人的 VLM Agent。单独的仿真进程加载一个 OmniGibson 场景，在 Kit 主线程把所有机器人的动作合并为一次 `env.step`，并提供原生 WebRTC 画面。规划器与 Agent 直接在同一进程下发任务和接收上报。只有仿真接口使用本机 HTTP。

## 高架水瓶接力

[高架交接场景](configs/scenes/high_shelf_transfer.yaml) 中，Franka 从 1.50 m 高架上取下水瓶，放在蓝色交接桌中央并撤回。中心确认水瓶已放稳后，Stretch 接手并送往绿色目标桌。详见[启动、验收和回放](docs/high-shelf-transfer.md)及[接口手册](docs/api.md)。

## 模型配置

中心规划器和机器人 Agent 默认读取仓库根目录的 `.env`。首次部署时参考 [.env.example](.env.example) 创建 `/home/yousatech/behavior/.env`，分别填入两组配置。已有文件请直接编辑，避免覆盖密钥。建议执行 `chmod 600 .env`，不要将密钥写入模板、场景文件或提交到 Git。

| 使用方           | 接口地址、模型名、密钥                                       | 其他设置                                                                                      |
| ---------------- | ------------------------------------------------------------ | --------------------------------------------------------------------------------------------- |
| 中心规划器       | `PLANNER_BASE_URL`、`PLANNER_MODEL`、`PLANNER_API_KEY` | `PLANNER_TIMEOUT` 为请求超时秒数。服务支持 JSON 对象模式时可设置 `PLANNER_JSON_MODE=true` |
| 所有机器人 Agent | `VLM_BASE_URL`、`VLM_MODEL`、`VLM_API_KEY`             | `AGENT_MAX_STEPS` 限制工具轮数，`AGENT_TASK_TIMEOUT` 限制每个子任务的执行秒数             |

两组配置可以使用不同厂商。地址保留服务要求的版本前缀，程序会追加 `/chat/completions`。中心模型需要根据任务和场景状态生成 JSON 任务图。机器人模型需要支持图像输入和工具调用，执行时会收到相机画面和动作反馈。

同名进程环境变量优先于文件。指定 `--env-file /path/to/settings.env` 后，两组模型和公共启动参数都从该文件读取，不再叠加根目录的 `.env`。`--planner-use-vlm` 仅让中心复用机器人的接口地址、模型名和密钥，两端仍独立配置代理和思考模式。

### 代理和思考模式

两端默认直连并关闭思考。以下六项未填写或留空时使用表中的默认值。

| 中心规划器 | 机器人 Agent | 默认值 | 可选行为 |
| --- | --- | --- | --- |
| `PLANNER_TRUST_ENV` | `VLM_TRUST_ENV` | `false` | `true` 让模型客户端读取控制器进程的代理、`NO_PROXY` 和 CA 证书环境变量 |
| `PLANNER_THINKING` | `VLM_THINKING` | `disabled` | `enabled` 开启思考，`auto` 省略思考相关参数，沿用模型服务默认值 |
| `PLANNER_REASONING_EFFORT` | `VLM_REASONING_EFFORT` | `low` | 可选 `low`、`high`、`max`，仅对开启思考的 DeepSeek 请求生效 |

例如，两端都使用 `deepseek-flash` 时，以下 `.env` 示例只为中心开启低强度思考，机器人保持关闭。保留已有地址和密钥。

```dotenv
PLANNER_TRUST_ENV=false
PLANNER_THINKING=enabled
PLANNER_REASONING_EFFORT=low

VLM_TRUST_ENV=false
VLM_THINKING=disabled
```

DeepSeek 使用 `thinking.type`，Qwen 使用 `enable_thinking`。未识别的模型不会收到厂商专用参数。切换到不支持思考开关的接口时，可将对应的 `*_THINKING` 设为 `auto`。

如需代理，在启动服务的 Linux 终端中导出 `HTTP_PROXY`、`HTTPS_PROXY` 和 `NO_PROXY` 等变量，并将对应的 `*_TRUST_ENV` 设为 `true`。只在仓库 `.env` 中填写代理地址不会将它导出到控制器进程。

服务在启动时读取配置。修改后请等任务结束，停止并重新启动服务。`/health` 的 `planner_configured` 和 `agent_configured` 只表示已加载模型配置。启动本身不会发起推理请求。查看[模型调用事件](docs/api.md#model-result)可对比规划和机器人决策耗时，连通性排查见[机器人 Agent 手册](docs/robot-agent.md#模型请求排查)。

## 公共启动参数

各场景共用根目录 `.env` 中的网络和 GPU 配置。下面是当前 Linux 服务器的设置。换机器时请按实际情况调整监听地址、WebRTC 地址和显卡编号。

```dotenv
BEHAVIOR_HOST=0.0.0.0
BEHAVIOR_PORT=18080
BEHAVIOR_WEBRTC_IP=10.192.48.203
BEHAVIOR_GPU=1
```

| 配置项                 | 命令行覆盖                    | 作用                                                                                                                                |
| ---------------------- | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `BEHAVIOR_HOST`      | `--host 127.0.0.1`           | 控制台和 API 的 HTTP 监听地址。`0.0.0.0` 监听所有 IPv4 接口，也可以指定本机 IPv4 地址、`localhost` 或主机名。未配置或留空时使用 `127.0.0.1` |
| `BEHAVIOR_PORT`      | `--port 18080`              | 控制台与中心 API 共用的 HTTP 端口，默认 `18080`                                                                                   |
| `BEHAVIOR_WEBRTC_IP` | `--webrtc-ip 10.192.48.203` | Isaac Sim WebRTC 客户端可达的服务器 IPv4 地址，不能填 `0.0.0.0`。留空时使用进程环境变量 `STRETCH_WEBRTC_IP`，未设置时沿用 `10.192.48.203` |
| `BEHAVIOR_GPU`       | `--gpu 1`                   | 仿真 GPU 编号，从 0 开始。留空时使用进程环境变量 `OMNIGIBSON_GPU_ID`，未设置时默认 1                                              |

**优先级从高到低为命令行参数、同名进程环境变量、选定的配置文件、程序默认值。** 命令行只覆盖本次启动显式指定的项目。`--host` 只影响 HTTP 监听，WebRTC 地址独立配置。

修改 `.env` 后，等待当前任务结束，执行 `bash behavior.sh stop`，再用 `bash behavior.sh status` 确认显示 `Not running` 后启动。直接重复 `start` 不会让现有进程重新读取配置。

## 在 Linux 服务器运行

```bash
ssh -p 35622 yousatech@10.192.48.203
cd /home/yousatech/behavior
conda activate behavior
python -m behavior_runtime check --scene configs/scenes/rs_int_dual.yaml
bash behavior.sh start --scene configs/scenes/rs_int_dual.yaml
bash behavior.sh status
curl -sS http://127.0.0.1:18080/health
```

`check` 校验场景并在 `launch` 中列出下次启动参数。`model_options.planner` 和 `model_options.agent` 分别显示两端选定的 `trust_env`、`thinking` 和 `reasoning_effort`，不输出密钥。检查过程不会启动 GPU 或调用模型。

前台运行可用 `python -m behavior_runtime serve` 加相同参数。默认场景是 [单机 Rs_int](configs/scenes/rs_int.yaml)。双机样例使用 [rs_int_dual.yaml](configs/scenes/rs_int_dual.yaml)。运行环境包含 Python 3.11、OmniGibson 3.9.1、Isaac Sim 5.1 和所需资产。[requirements.txt](requirements.txt) 只列出控制端依赖。脚本还用到 Linux 的 flock、/proc 和支持 pidfd 的系统 Python 3。

- `status` 表示进程是否在运行。初次加载需要等待，`/health` 的 `simulation_ready` 表示仿真就绪，`ready` 表示可以接收新的执行请求，`active_task_id` 标识当前任务。
- `bash behavior.sh stop` 请求中心停止，中心会取消正在执行的任务并回收它启动的仿真。等待 `status` 显示停止后再切换配置。重复 `start` 不会替换现有实例。日志见 `runtime/behavior.log` 和 `records/sessions/<session>/console.log`。
- 已有同版本独立仿真时可用 `--attach --sim-port 18765`，并保持 `--scene` 与 `--records` 一致。附加模式退出不会停止独立仿真。单个世界只运行一个控制端。不要同时启动多个 Uvicorn worker。

## 从工作站访问

### 局域网任务控制台

按[公共启动参数](#公共启动参数)配置后，以上双机命令就会启用局域网访问。切换到其他场景也只需更改 `--scene`。如果要临时改用 GPU 0 和 HTTP 端口 18081，可以先检查再启动，文件中的监听地址和 WebRTC 设置保持不变。

```bash
python -m behavior_runtime check --scene configs/scenes/rs_int_dual.yaml --gpu 0 --port 18081
# 确认没有服务在运行，且 GPU 0 和 18081 端口可用后再启动
bash behavior.sh start --scene configs/scenes/rs_int_dual.yaml --gpu 0 --port 18081
```

使用端口 18080 时，浏览器可直接打开 [Behavior 任务控制台](http://10.192.48.203:18080/)，服务器本机也可用 [127.0.0.1](http://127.0.0.1:18080/)。若覆盖了端口，记得同步修改浏览器地址和下方的 `API` 变量。点击「填入示例」选择指令，使用「仅规划」查看任务图，或用「规划并执行」运行任务。详情、历史查询、全景快照、视角调整和重置操作见[控制台手册](docs/web-console.md)。页面由 FastAPI 直接提供，无需安装 Node.js 或另启服务。

**服务没有登录鉴权，也不按客户端 IP 筛选请求。** 能连接到 HTTP 端口的用户都能查看历史、下发任务和重置场景。请仅在可信网络使用。仿真内部端口 `18765` 保持回环监听。

### 本机访问和 SSH 隧道

只需本机访问时，设置 `BEHAVIOR_HOST=127.0.0.1`，或在本次启动时覆盖监听地址。

```bash
bash behavior.sh start --scene configs/scenes/rs_int_dual.yaml --host 127.0.0.1
```

若需要从工作站访问本机监听的服务，可建立 SSH 隧道。

```bash
ssh -N -L 18080:127.0.0.1:18080 -p 35622 yousatech@10.192.48.203
```

保持隧道打开，访问[任务控制台](http://127.0.0.1:18080/)或[交互式文档](http://127.0.0.1:18080/docs)。在 **Isaac Sim WebRTC Streaming Client** 中直接连接 `10.192.48.203`，工作站需要能访问服务器的 TCP 49100 信令和 UDP 47998 媒体端口。中心 HTTP 隧道不会转发 WebRTC 媒体。使用 `GET /stream` 查看实际配置，跨主机部署时设置 `BEHAVIOR_WEBRTC_IP` 或 `--webrtc-ip`，可选 `--signal-port` 和 `--media-port`。WebRTC 连接由 Isaac Sim 提供。扩展启用和端口监听并不保证客户端网络可达。

## 下发与跟踪任务

以下命令用 Bash 调用中心 API，默认执行。只想先看计划时给请求增加 `"plan_only":true`。每次提交生成独立的运行 ID，只有成功验证依赖关系的计划才能执行。

```bash
API=http://127.0.0.1:18080
curl -fsS "$API/robots"
ID=$(curl -fsS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"让两台机器人各自观察夹爪，最后由 robot_1 汇总两份结果。"}' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
curl -fsS "$API/tasks/$ID"
curl -fsS "$API/tasks/$ID/events?after=0&limit=100"
```

| 方法与路径                                   | 行为                                                                                                    |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| `GET /`、`GET /scene/overview.jpg`       | 任务控制台与当前会话的全景快照                                                                          |
| `GET /tasks?details=true&limit=20`         | 包含指令、场景、模式、时间、节点统计的近期任务摘要                                                      |
| `GET /health`、`GET /stream`             | 就绪状态、模型是否配置、活动任务、WebRTC 地址与端口                                                     |
| `GET /scene`、`GET /robots`              | 实时场景、物体关系、机器人姿态和当前子任务                                                              |
| `PUT /viewer/camera`                       | 临时设置全景视角。返回 202，查看 `/scene` 的 `viewer.status` 确认生效。机器人头部和腕部相机不受影响 |
| `POST /tasks`                              | 字段为 `task` 和可选 `plan_only`。返回 202、`id` 和响应头 `Location`                            |
| `GET /tasks?limit=20`、`GET /tasks/{id}` | 近期任务和运行详情，包含 `plan`、各节点 `tasks`、`summary` 及 `error`                           |
| `GET /tasks/{id}/events?after=0&limit=100` | 按 `seq` 递增分页。下一次传入上页最后的 `seq`                                                       |
| `POST /tasks/{id}/cancel`                  | 取消规划或停止下发并通知活动机器人。取消请求被接受后仍需查询终态                                        |
| `POST /reset`、`GET /resets/{id}`        | 空闲时恢复全场初始快照并校验，返回 202 及查询路径，保留历史记录                                         |

```bash
curl -fsS -X PUT "$API/viewer/camera" -H 'Content-Type: application/json' \
  -d '{"camera_eye":[0.26,0.83,2.05],"camera_target":[0.26,-0.26,0.42],"focal_length_mm":7.4}'
```

一个场景同时接受一条用户指令，图内允许并发。忙碌时返回 409，模型缺失或场景摘要不符时返回 503。初始状态为 `planning`，执行中为 `running`，取消中为 `cancelling`。终态包括 `planned`（仅规划）、`succeeded`、`failed`、`cancelled` 和 `interrupted`。若有动作结果未确认，节点为 `unknown`，`/health` 中 `requires_reset` 为真。确认现场安全后重置或重启场景，不会自动重放动作。

## 配置和扩展

1. 从 `configs/scenes/` 复制场景 YAML。修改 `scene.simulation.scene_model` 等 OmniGibson 参数，以及 `environment`、`render`、`task`。新场景需要可用的模型资产、可通行地图、物体空间和合适的 `stream` 观察视角。
2. `objects` 的每项定义唯一 `id`、显示名、`roles` 和 `simulation` 参数。位置按米给出。可抓物用 `graspable`，台面用 `surface`，容器用 `container`。导航工位要加 `navigation_station` 和 `approach`，其中 `offset_xy` 为相对物体中心的世界坐标偏移，`yaw_deg` 为抵达朝向。其他角色有 `obstacle`、`observable`。
3. 物体实际摆位取自 `simulation.position`。`initial_relations` 的 `on`、`inside` 用于启动和重置校验，需与摆位相符。每次规划重新读取当前的支撑、包含、夹持关系。
4. `robots` 按实例声明 `id`、`type`、分工说明、`position` 和单位四元数 `orientation`（xyzw）。增加同型号机器人只需新增实例并选择不碰撞的出生位置。双机样例让两台 Stretch 分别负责蓝桌和棕桌。
5. `configs/robot_types/<type>/robot.yaml` 指定控制器、Agent 实现、相机挂点和仿真参数。[型号技能文件](configs/robot_types/stretch/skills.yaml) 定义技能说明、参数、限制与目标角色。缺少所需角色的技能不会暴露给模型。修改场景或型号后重启。
6. 各型号的实现集中在 [robot_agents/](robot_agents/)，包括 Fetch、[Franka Panda](configs/robot_types/franka/skills.yaml)、Freight、R1、Stretch 和 TurtleBot。公共逻辑位于 [robot_agent/](robot_agent/)。实例可以通过 `workspace.reachable_surfaces` 声明可操作的台面。新增型号通过 [RobotPlugin](robot_agent/plugin.py) 关联提示词、技能和仿真适配器，参见[机器人 Agent 架构](docs/robot-agent.md)和[新型号 VLM Agent 接入教程](docs/add-robot-vlm-agent.md)。固定臂使用经过标定的侧抓通道。底盘近距保护和资源冲突检查不提供全局多机避障。

## 调度和追溯

[中心规划器](central_planner/planner.py) 每次规划时读取 [系统提示词](central_planner/prompts/system.md)，结合场景描述、当前实体状态、型号技能和用户任务生成 DAG。节点有四个基础字段。放到台面的搬运节点还可声明 `placement`，指定物品 `object` 和目标表面 `target`，供中心核对实际落点。示例中两个节点并行，第三个节点等两份结果都成功才会运行。

```json
{
  "tasks": [
    {"id":"left","robot_id":"robot_1","description":"查看蓝桌 blue_table","depends_on":[]},
    {"id":"right","robot_id":"robot_2","description":"查看棕桌 brown_table","depends_on":[]},
    {"id":"join","robot_id":"robot_1","description":"汇总观察结果","depends_on":["left","right"]}
  ]
}
```

[任务图模型](central_planner/models.py) 校验节点、机器人和依赖关系。[拓扑调度器](central_planner/scheduler.py) 在直接前置节点全部成功后下发任务。同一实例只运行一个节点，空闲的不同实例可以并发。每个节点分配独立的 `task_id`，下发时附带直接前置节点的摘要。每个 [VLM Agent](robot_agent/worker.py) 有独立上下文，按型号读取提示词和相机。任务完成必须调用 `report_task_result(task_id, success, summary, failure_reason)`，失败时原因必填。声明放置目标的节点还须通过[物理校验](behavior_runtime/placement.py)。任一节点失败即停止下发，尝试取消并行任务，其余未运行节点记为 `skipped`，不重新规划。

通过 `GET /tasks/{id}` 查看[模型用量](docs/api.md#model-usage)。`model_usage.total` 包含中心规划和机器人执行，`planner` 和 `agent` 分别统计两者，`robots` 按机器人分组。点击控制台里的任务图节点可核对该节点的模型调用步数和 Token 消耗。每一步对应一次模型请求，包括生成最终上报的请求。

默认归档根目录为 `records/`，可用 `--records` 指定。任务和子任务各自的 `result.json` 均保存 `model_usage`。

| 位置                                    | 内容                                                                                                            |
| --------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `behavior.sqlite3`                    | 会话、任务、节点、动作和事件索引，重启后可查                                                                    |
| `runs/<run_id>/`                      | 用户请求、场景快照、解析后的配置、事件和汇总结果 `result.json`                                                |
| `runs/<run_id>/planning/`             | 规划提示词、脱敏的模型响应、校验结果及通过校验的 `dag.json`                                                   |
| `runs/<run_id>/tasks/<task_id>/`      | 节点输入、报告、消息与观测图片，Linux 下 `simulation` 链接到相应仿真记录                                      |
| `sessions/<session>/`                 | 初始状态、配置、控制台日志、全景最新帧及重置记录                                                                |
| `sessions/<session>/tasks/<task_id>/` | `trajectory.jsonl` 按动作逐步保存底盘姿态、头部、机械臂和夹爪关节、控制指令，另存技能事件、物理检查及动作结果 |

用 `run_id`、`node_id`、`task_id`、`robot_id`、`action_id` 关联记录。只有执行物理动作时才产生逐步轨迹。保留完整 `records` 目录以便归档查阅。模型密钥不应写入场景文件。记录含任务文本与图像，应限制访问和监控磁盘使用。

## 验证

```bash
python -B -m unittest discover -s tests -t .
```

在专用且空闲的仿真中，可额外运行下列集成测试。测试使用本地脚本模型和临时控制端，不请求真实模型。它会实际转动机器人头部，验证调度、结果上报、失败停派及轨迹关联。临时控制端的测试记录随测试结束清理，仿真动作保留在对应 session 内。测试时不要并行提交其他任务。

```bash
python -B -m tests.verify_fleet_sim --scene configs/scenes/rs_int_dual.yaml --records records
```
