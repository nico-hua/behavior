# Stretch VLM Agent

在服务器 Bash 中进入 `/home/yousatech/behavior/stretch_vlm_agent`。机器人和 Agent 共用 FastAPI 入口 `http://127.0.0.1:18765`，交互式接口文档位于 `/docs`。`service.sh` 管理仿真及公共 HTTP 接口。`agent_service.sh` 管理模型工作进程，通过项目内的 Unix 套接字接收任务。更换模型时可单独重启 Agent。

## 配置与启动

```bash
cd /home/yousatech/behavior/stretch_vlm_agent
nano .env
```

在已有的 `.env` 中填写对应厂商或地域的实际配置。`VLM_BASE_URL` 应为基础地址，程序会自动追加 `/chat/completions`。北京百炼工作空间可使用下面的形式，替换工作空间 ID 和密钥。兼容服务需同时支持 Chat Completions、多图片输入及原生工具调用。

```dotenv
VLM_BASE_URL=https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
VLM_MODEL=qwen4-max
VLM_API_KEY=填入实际密钥
```

Agent 的 Python 环境需要安装 `httpx`，用于可取消的模型 HTTP 请求。启动脚本默认使用 `python3`，可通过 `AGENT_PYTHON` 指定其他已安装依赖的解释器。

`.env` 仅供当前用户读取，同名进程环境变量优先于文件。首次启动执行 `./service.sh start` 和 `./agent_service.sh start`，等待机器人健康检查返回 `ready: true`。更换模型后执行以下命令。

```bash
./agent_service.sh restart
curl --noproxy '*' -fsS http://127.0.0.1:18765/agent/health | jq
curl --noproxy '*' -fsS http://127.0.0.1:18765/health | jq
```

Agent 的 `configured: true` 表示配置已填写。模型服务是否接受该凭证和模型名，需要通过一次实际任务验证。机器人需返回 `ready: true`。可选配置为 `ROBOT_BASE_URL`、`AGENT_MAX_STEPS`（默认 24）和 `AGENT_TASK_TIMEOUT`（默认 600 秒）。模型请求会发送用户的任务和真实机载图像到配置的服务。

## 用 curl 提交任务和查询结果

在服务器的 Bash 终端执行下面的命令。提交和查询都只需要 `curl`。

**1. 提交任务**

复制整条命令即可提交一次任务。要换任务，修改 `task` 字段里的中文描述。接口返回 HTTP 202 和一个 `id`，复制 `id` 的值（不含引号）。

```bash
curl --noproxy '*' -sS -X POST 'http://127.0.0.1:18765/tasks' \
  -H 'Content-Type: application/json' \
  -d '{"task":"看看蓝色桌上有什么，并说明你依据的是头部还是腕部画面。"}' \
  -w '\n'
```

**2. 查询任务结果**

复制下面两行一起执行，按提示粘贴刚才的 `id` 并回车。返回的 `status` 为 `queued`、`running` 或 `cancelling` 时，稍后再执行一次查询。结束后查看 `answer`，失败原因和逐步调用记录分别在 `error` 和 `steps` 中。

```bash
read -r -p '请粘贴任务 ID 并回车：' task_id &&
  curl --noproxy '*' -sS -X GET "http://127.0.0.1:18765/tasks/$task_id" -w '\n'
```

<details>
<summary>可选：自动等待结果（需要 jq）</summary>

在刚才查询的同一终端执行，沿用已输入的 `task_id`。

```bash
while result=$(curl --noproxy '*' -fsS "http://127.0.0.1:18765/tasks/$task_id"); do
  case "$(jq -r '.status' <<< "$result")" in
    queued|running|cancelling) sleep 1 ;;
    *) jq '{id,status,answer,error}' <<< "$result"; break ;;
  esac
done
```

</details>

**3. 取消正在执行的任务**

一起复制下面两行，粘贴要取消的任务 ID。收到 `cancelling` 后，用上面的查询命令查看最终状态。已经执行的动作及任务消息、图片仍可复查。

```bash
read -r -p '请粘贴任务 ID 并回车：' task_id &&
  curl --noproxy '*' -sS -X POST "http://127.0.0.1:18765/tasks/$task_id/cancel" -w '\n'
```

其他任务可以试“看看蓝桌上有什么”“看看棕桌上的水瓶在哪里”或“把水瓶放进垃圾桶”。也可以要求模型寻找画面中可能没有的物品，例如红色杯子。模型可以直接回答“在已观察的范围内没有找到”，此时任务状态同样为 `succeeded`，表示此次运行已获得答复。

## 运行过程

每个任务从用户原文和当前双摄开始，每轮由模型决定一个工具。可用动作是 `look`、`look_at_gripper`、`navigate`、`move_base`、`rotate_base`、`pick`、`place_on`、`place_in`、`release`。可读工具是 `get_robot_pose` 和 `observe`。`look` 的角度为绝对度数，水平正左负右、俯仰正上负下。要从头部看夹爪和周围工作区，可以直接调用无参数的 `look_at_gripper`。再看动作后返回的 HEAD 画面。手臂姿态会改变夹爪在 HEAD 中的位置，抓取前仍需用 WRIST 检查对齐。`navigate` 用于先到达蓝桌、棕桌或垃圾桶旁。要抓物品时，先观察它在哪张桌上，再导航到这张桌子。停车后，若腕部画面显示需要微调，Agent 可以调用 `move_base` 前进或后退 10–20 厘米，或用 `rotate_base` 原地左转或右转 5–30 度。两者以当前车身为参照，每次调整后都能取得新的机载观测。模型通过机载画面观察环境，通过工具读取自身位姿和技能反馈。操作者可通过机器人接口查询场景真值或重置。

系统提示保存在 `agent/prompts/system.md`，其中列出三个导航工位和两种可抓物。`can`（易拉罐）和 `water_bottle`（水瓶）可作为 `pick` 的目标，也可作为 `place_on` 和 `place_in` 的持有物。`blue_table` 和 `brown_table` 可作为 `place_on` 的目标台面，`trash_bin` 可作为 `place_in` 的目标容器。工具按参数用途校验这些 ID。门、地板等其他物体只要在画面中可见，模型也可以描述。

动作提交后按原动作 ID 查询终态。每一轮的图像按“HEAD 头部标签 → 头部 JPEG → WRIST 腕部标签 → 腕部 JPEG”发送，携带各自的采样编号和时间。动作后只采用终态之后采集的新图；缺帧会标明对应相机。图像由本机读取并编码为图像内容传给模型。模型自行决定何时结束，并直接返回自然语言答复。消息、采样编号、动作 ID 和执行结果仍随任务归档，方便后续监控和独立验收。

提交任务时，HTTP 202 表示已受理，409 表示 Agent 正忙，503 可表示模型配置尚缺。终态为 `succeeded`、`incomplete`、`failed` 或 `cancelled`。动作结果不明确时 Agent 停止继续驱动机器人。任务状态、工具事件、动作 ID 和采样信息保存在 `records/tasks/tasks.sqlite3`。重启 Agent 会将未完成的任务标为中断，已下发的机器人动作可能继续完成。

## 查看每次任务的消息与图片

提交任务和查询任务的响应中，`message_log` 给出消息文件相对于 `AGENT_RUNS_DIR` 的路径。默认目录是 `/home/yousatech/behavior/stretch_vlm_agent/records/tasks`。每次提交都会生成独立的任务 ID，即使任务描述相同也会分开保存。

```text
records/tasks/<任务ID>/
  task.json             # 受理信息与原始任务
  result.json           # 任务结束后生成，包含状态、答复、错误和步骤
  messages.jsonl        # 按顺序追加的消息
  images/               # 头部与腕部 JPEG
  robot_actions.jsonl   # 执行机器人动作时记录动作、技能事件及物理检查
  recording/            # 使用录像命令时生成，包括 trial.mp4 和 recording.json
```

`messages.jsonl` 按执行顺序写入，每行一条 JSON 消息。`seq` 是消息序号，`step` 是循环轮次，`at` 是记录时间。`system` 保存系统提示，`user` 包含用户原文及后续传感器观测，`assistant` 包含模型发出的工具调用或最终答复，`tool` 保存工具返回。用 `tool_calls[].id` 和 `tool_call_id` 对应一次调用和它的结果。任务中断前已经写入的消息仍可查看，终态与错误原因在任务查询接口中。历史任务的 `message_log` 为 `null` 时，表示该任务没有消息归档。

**在服务器上查看完整消息**。复制整段，在提示出现后输入任务 ID。需要与服务一致的 `AGENT_RUNS_DIR`，下例使用默认目录。

```bash
read -r -p '请粘贴任务 ID 并回车：' task_id &&
  jq . "/home/yousatech/behavior/stretch_vlm_agent/records/tasks/$task_id/messages.jsonl"
```

**列出每轮的图片**。在同一终端运行以下命令。输出三列分别是轮次、相机和图片路径。进入任务目录后即可按路径打开原始 JPEG。复制整个任务目录后，这些相对路径仍然有效。

```bash
(cd "/home/yousatech/behavior/stretch_vlm_agent/records/tasks/$task_id" &&
  jq -r 'select(.content | type == "array") | .step as $step | .content[] | select(.type == "image_path") | [$step, .camera, .path] | @tsv' messages.jsonl)
```

观测中的 `camera` 取值为 `head` 或 `wrist`。采样编号和采集时间可在同一消息的相机文字标签中查看。缺帧时保留 `unavailable` 标记。实际发给模型的每一张相机图都收在本次任务的 `images/` 里。

## 服务维护

```bash
./agent_service.sh status
tail -f runtime/agent/console.log
```

使用 `./agent_service.sh stop` 可单独停止 Agent。仅在机器人接口未运行时执行 `./service.sh start`。提交任务、查询结果以及直接操作机器人的命令见[HTTP 接口文档](API.md)。模型地址的地域规则见[百炼兼容接口文档](https://www.alibabacloud.com/help/en/model-studio/qwen-api-via-openai-chat-completions)。

## 录制自然语言任务

仿真默认在 `runtime/overview.jpg` 更新全景图。录制器会等待全景、头部和腕部画面就绪，再提交一次任务。VLM 收到头部和腕部图像，全景供回放使用。

```bash
cd /home/yousatech/behavior/stretch_vlm_agent
/home/yousatech/miniconda3/envs/behavior/bin/python -B -m tools.record_trial \
  --overview-file "$PWD/runtime/overview.jpg" \
  --task '找到棕桌上的水瓶并把它放进垃圾桶。' --fps 6
```

用录制器返回的任务 ID 打开 `records/tasks/<任务ID>/recording/trial.mp4`。`recording.json` 记录时间、帧数和相机采样情况。使用上面的普通 POST 提交任务时会保存消息和原始图片。需要导出一份录像副本时，可为录制器指定 `--output-dir`。
