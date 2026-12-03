# Stretch 仿真与视觉语言 Agent 整体设计

系统在同一个 OmniGibson 场景中支持两种操作方式。应用可以用 HTTP 直接控制 Stretch，也可以提交自然语言任务，由视觉语言模型（VLM）根据头部、腕部画面反复选择技能。两种方式共用同一台仿真机器人和同一组动作接口。场景、启动和操作说明分别见[项目概览](README.md)、[Agent 使用指南](AGENT_GUIDE.md)和[HTTP 接口文档](API.md)。

## 进程与通信

```mermaid
flowchart LR
    U["应用或 curl"] -->|"HTTP · 127.0.0.1:18765"| API["FastAPI 公共入口"]
    API -->|"任务与 Agent 健康查询 · Unix 套接字"| A["Agent 任务进程"]
    A -->|"读取观测、提交动作、查询动作"| API
    A <-->|"带双摄和工具定义的模型请求"| V["VLM 服务"]
    API -->|"动作或重置请求"| S["仿真主线程"]
    S -->|"状态、位姿、物品和相机快照"| API
    S -->|"WebRTC 视频流"| W["Isaac Sim Streaming Client"]
```

`service.sh` 启动仿真进程，同时在后台线程运行 Uvicorn 和 FastAPI。HTTP 线程读取已发布的快照，或登记待执行的操作。只有仿真主线程推进物理世界、读取 Kit 场景并控制机器人。WebRTC 默认使用 TCP 49100 传输信令、UDP 47998 传输媒体。机载相机的 HTTP 接口可以独立返回单帧 JPEG。

`agent_service.sh` 启动独立的 Agent 进程。FastAPI 将任务提交、查询、取消和 Agent 健康检查转交给本机的 `runtime/agent.sock`。Agent 通过相同的公共 HTTP 入口读取相机并调用技能。更换模型配置可以单独重启 Agent，保留当前仿真会话。

## 模块与修改入口

以下路径均相对于项目根目录。

| 目录 | 开发时从哪里入手 |
|---|---|
| `agent/` | `prompt.py` 从 `prompts/system.md` 加载 Markdown 系统提示，包含机器人身份、双摄观察规则、蓝桌／棕桌／垃圾桶三个导航工位，以及易拉罐和水瓶的抓放用途。`tools.py` 定义模型可选工具及参数校验，`robot_client.py` 实现动作提交、轮询和双摄采样，`loop.py` 组织对话、工具调用与终止判断。 |
| `api/` | `app.py` 定义公共路由，`robot.py` 管理机器人快照和待执行操作，`agent_socket.py` 与 `tasks.py` 负责跨进程转交及处理任务请求。 |
| `robot/` | `scene.json` 配置场景和初始摆位，`serve.py` 驱动仿真循环，`executor.py` 与 `adapter.py` 实现技能，`reset_scene.py` 恢复启动快照。 |
| `test/`、`tools/` | 回归测试集中在 `test/`。`tools/record_trial.py` 提交并录制一次自然语言任务。 |

## 一次自然语言任务的执行过程

1. **受理。** 客户端提交 `POST /tasks`。Agent 登记任务、建立独立目录并启动工作线程。返回的 HTTP 202 含任务 ID；客户端可以立即用 `GET /tasks/{task_id}` 查看进度。Agent 同时只执行一个任务，占用期间再次提交会得到 HTTP 409。
2. **首次观察。** Agent 将系统提示写为 `system` 消息，将用户指令写为 `user` 消息，再追加一条含传感器反馈的多模态 `user` 消息。头部图面向工作区，腕部图面向夹爪附近。每张图前分别标有 `HEAD` 或 `WRIST`、采样编号和采集时间。
3. **一次决策。** Agent 把消息和工具定义发给模型。模型可选 `look`、`look_at_gripper`、`navigate`、`move_base`、`rotate_base`、`pick`、`place_on`、`place_in`、`release` 九个动作，也可用 `observe` 获取新观测、用 `get_robot_pose` 查询底盘位姿。每轮最多执行一个工具；如果模型在一轮返回多个调用，Agent 将错误反馈给模型，让它重新选择。
4. **执行与再观察。** 动作经 `POST /actions` 获得动作 ID，Agent 用该 ID 查询动作终态，将工具结果作为 `tool` 消息返回，并用 `tool_call_id` 对应模型发起的调用。随后采集新图，继续下一轮。只要求观察的任务可以看到首帧后直接作答。
5. **结束。** 模型自行决定何时停止调用工具，直接用自然语言答复用户。模型这轮未发起工具调用且返回非空文本时，Agent 将答复写入 `answer`，并以 `succeeded` 结束本次运行。任务归档中的消息、图片、动作 ID 和物理检查记录可供独立核验实际结果。

双摄采样会检查会话 ID 和各相机的采样编号。有动作结束时间时，只有晚于该时间的帧才能作为动作后反馈。客户端优先获取同一采样编号的图像对；等待到限时保留实际取得的帧，各自携带原始采样信息，缺失的一路标为 `unavailable`。在有效会话中若两路首帧都缺失，任务以 `incomplete` 结束。为控制模型上下文，每轮保留最近观测的图像，较早轮次只发送文字和采样信息；磁盘归档仍保留每轮原图。

## 并发、终态与恢复

任务 ID 标识整次自然语言任务。动作 ID 标识一次机器人技能或重置操作。模型的工具调用 ID 用于关联对话消息，仿真执行器的 `skill_id` 用于关联技能事件和物理检查。排查“模型要求了什么，机器人实际做了什么”时，可从任务的 `steps[].action_id` 查到同一任务的 `robot_actions.jsonl`，再对照其中的 `skill_id`。

机器人在任一时刻只接受一个动作或重置。HTTP 202 表示请求已获接收，实际执行发生在仿真主线程。Agent 任务的 `busy` 覆盖整个任务；机器人 `busy` 仅覆盖正在排队或执行的单次操作。直接调用机器人的客户端与 Agent 共享这个操作位置。

| 任务终态 | 触发情形 |
|---|---|
| `succeeded` | Agent 循环正常结束，模型已返回最终答复。例如模型回答“当前无法辨认目标”也属于正常结束。 |
| `incomplete` | 例如任务达到轮数或时间上限、动作提交后的结果无法确认、执行中仿真会话更换，或模型结束调用工具时回复为空。 |
| `failed` | 例如仿真尚未就绪、模型请求失败，或关键消息无法归档。 |
| `cancelled` | 操作者按任务 ID 取消，Agent 已结束本轮执行。 |

操作者可通过 `POST /tasks/{task_id}/cancel` 停止任务。取消期间 Agent 继续占用任务执行位置，结束对模型回复的等待，停止下发新技能，并按动作 ID 通知机器人停止本任务正在执行的技能。先前采集的消息、图片和动作记录保留在原任务目录中。

网络异常时，客户端可以按已知动作 ID 重试只读查询。若提交是否成功或动作最终状态仍无法确认，Agent 停止发出后续动作。Agent 重启后，SQLite 中仍为 `queued`、`running` 或 `cancelling` 的任务会标为 `incomplete`，已交给仿真的动作可能继续执行。机器人动作查询在当前仿真进程中保留最近 128 条记录，跨会话复盘使用持久化归档。

## 数据归档与现场复核

| 默认位置 | 保存内容与用途 |
|---|---|
| `records/tasks/tasks.sqlite3` | 保存任务状态及按时间追加的步骤，支持按任务 ID 查询与重启恢复。 |
| `records/tasks/<任务ID>/` | `task.json` 保存提交信息，`result.json` 保存终态及步骤。`messages.jsonl` 按顺序保存对话，图片块通过相对路径指向同目录 `images/` 下的原始 JPEG。复制整个目录即可复盘。 |
| `records/tasks/<任务ID>/robot_actions.jsonl` | 执行机器人动作后，关联该动作的执行器事件与仿真物理检查。 |
| `records/tasks/<任务ID>/recording/` | 通过录制器提交时，生成含全景、头部、腕部画面的 `trial.mp4` 与记录时间和帧数的 `recording.json`。 |
| `records/sessions/<会话ID>/` | 保存整个会话的控制台日志、技能事件、物理检查和重置记录，覆盖通过 HTTP 直接执行的操作。`runtime/latest` 指向最近启动的会话。 |

模型能获得机载图像、自身位姿和经过筛选的技能反馈。完整物品几何数据可由调用方查询 `GET /scene/objects`，全景图供录制器回放，物理检查供操作者验收。三者均在模型工具列表之外。

## 配置与运行

Agent 启动时读取项目根目录的 `.env`，同名进程环境变量优先。`VLM_BASE_URL`、`VLM_MODEL` 和 `VLM_API_KEY` 决定模型服务；客户端在基础地址下调用 `/chat/completions`。接入的模型需支持在同一对话中使用多张图片和原生工具调用。默认上限是 24 轮工具调用和 600 秒，由 `AGENT_MAX_STEPS` 和 `AGENT_TASK_TIMEOUT` 调整。`AGENT_RUNS_DIR` 可以覆盖任务档案的默认根目录。

场景是否就绪看 `GET /health`。通过 `GET /agent/health` 可以确认 Agent 进程可达、模型配置已填写以及当前是否有活动任务。模型服务是否接受配置的凭证和模型名，可以通过一次只读观察任务验证。启动、配置和录像操作见 [Agent 使用指南](AGENT_GUIDE.md)。接口参数、响应字段及可复制命令见 [HTTP 接口文档](API.md)。
