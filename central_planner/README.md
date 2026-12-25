# 多机器人中心规划 Agent

> 本文介绍旧版独立服务。多机器人统一场景、中心 API 和 WebRTC 的启动与调用请看[根目录说明](../README.md)。两套入口会占用相同端口，请勿同时启动。

中心规划器接收一条自然语言指令，读取场景和机器人状态，调用一次大模型生成任务有向无环图（DAG）。程序校验整张图后，按依赖和资源占用派发子目标。机器人本地 Agent 负责具体操作，例如导航、对齐、抓取和松爪。

全部命令从 `behavior` 仓库根目录运行。中心规划器使用独立的 Python 环境即可，无需导入 OmniGibson 或 Stretch 的 Python 包。

## 1. 先跑离线示例

使用 Python 3.10 或以上版本。

```bash
python -m pip install -r central_planner/requirements.txt
python -m central_planner demo
python -m unittest discover -s central_planner/tests -t . -v
```

`demo` 使用 [双机器人配置](examples/simulated.json) 和 [固定 DAG](examples/demo.json)，无需模型密钥、仿真服务或 GPU。两台同型号机器人分别把水瓶放入回收桶、把易拉罐放上托盘。两项搬运结束后，第三个节点读取共享模拟场景，报告两件物品的位置。模拟器只更新对象状态，用于验证任务调度。

```mermaid
flowchart LR
    A[搬运易拉罐] --> C[汇总两件物品位置]
    B[回收水瓶] --> C
```

仅查看离线示例的 DAG，或执行一份已编辑的模拟计划。

```bash
python -m central_planner plan --config central_planner/examples/simulated.json --plan-file central_planner/examples/demo.json
python -m central_planner run --config central_planner/examples/simulated.json --plan-file central_planner/examples/demo.json
```

## 2. 独立配置中心模型

在 `central_planner/.env` 中填入中心模型配置。如果文件尚不存在，复制 [planner.env.example](planner.env.example) 并重命名为 `.env`。本地配置文件已被 Git 忽略。

```dotenv
PLANNER_BASE_URL=http://127.0.0.1:8000/v1
PLANNER_MODEL=your-model-id
PLANNER_API_KEY=
PLANNER_TIMEOUT=90
PLANNER_JSON_MODE=false
```

| 变量 | 作用 |
| --- | --- |
| `PLANNER_BASE_URL` | OpenAI 兼容服务的 API 根地址。保留厂商要求的 `/v1` 等前缀，SDK 会追加 `/chat/completions` |
| `PLANNER_MODEL` | 厂商提供的模型或部署名称 |
| `PLANNER_API_KEY` | 只发送给中心模型服务。本地免认证服务可留空 |
| `PLANNER_TIMEOUT` | SDK 请求超时，默认 90 秒 |
| `PLANNER_JSON_MODE` | 默认关闭。厂商支持 JSON 对象模式时可设为 `true`，发送 `response_format={"type":"json_object"}` |

中心模型使用 OpenAI Python SDK 的 `AsyncOpenAI` 和 Chat Completions 接口。模型只需理解文本和输出 JSON，无需视觉或工具调用能力。更换兼容厂商时修改根地址、模型名和密钥即可。可用 `--env-file 路径` 选择另一份中心模型配置。同名 `PLANNER_*` 进程环境变量优先于文件。规划器不会加载 `stretch_vlm_agent/.env`，也不会回退使用 `VLM_*` 或 `OPENAI_API_KEY`。两个服务各自配置密钥。

配好模型后，可以先使用模拟数据检验自然语言规划，再执行保存的计划。

```bash
python -m central_planner plan "把水瓶放进回收桶，把易拉罐放上托盘，搬完后报告它们的位置" --config central_planner/examples/simulated.json --output plan.json
python -m central_planner run --config central_planner/examples/simulated.json --plan-file plan.json
```

- `plan` 只读场景、查询机器人状态、生成和显示已校验的 JSON DAG，绝不会提交本地任务。
- `run "自然语言指令"` 生成计划并直接执行。
- `--plan-file` 与自然语言参数二选一。加载已有计划时跳过中心模型调用，重新读取现场数据并校验所有节点。计划文件只保存 DAG，使用文件执行时归档会注明来源文件名。
- 无法解析的输出、截断的回答、空计划和不合法的计划都会终止流程。没有自动重规划。

## 3. 对接 Stretch 真实仿真

在运行仿真的 Linux 主机上，按 [Stretch 启动说明](../stretch_vlm_agent/README.md) 完成环境和本地 VLM 配置。默认配置使用回环地址，建议在同一台主机运行中心规划器，并让它可以只读访问本地 Agent 的任务归档。

```bash
cd stretch_vlm_agent
./service.sh start
./agent_service.sh start
./service.sh status
./agent_service.sh status
cd ..
```

等待仿真 `ready=true`，确认本地 Agent 已配置且空闲。默认机器人地址和能力表在 [config.json](config.json)。

### 通过 HTTP 向中心规划器提交任务

用户统一访问中心规划器的 **18080** 端口。原有 **18765** 端口留给中心规划器读取场景、下发子任务和查询 Stretch 状态。

在仓库根目录启动常驻服务，保持终端运行。

```bash
python -m central_planner serve
```

若先使用双机器人模拟场景，改用下面的启动命令。此时仍需配置中心模型，无需启动 Stretch。

```bash
python -m central_planner serve --config central_planner/examples/simulated.json
```

服务默认监听 `http://127.0.0.1:18080`，可打开 [交互式接口文档](http://127.0.0.1:18080/docs) 调试。支持 `--host`、`--port`、`--config`、`--env-file` 和下文的轮询、超时与归档选项。修改配置文件后重启服务。当前服务没有内置身份认证，建议保持本机监听。远程访问可以使用 SSH 端口转发。

| HTTP 请求 | 用途 |
| --- | --- |
| `GET /health` | 查询模型是否配置、中心是否忙碌及活动任务 ID。健康检查不会请求模型或机器人 |
| `POST /tasks` | 传入 JSON 对象，`task` 是 1 至 4096 字符的自然语言指令，也可使用 `instruction`，二者只传一个 |
| `GET /tasks/{id}` | 查询中心任务的 DAG、每个子任务的机器人、对应的本地任务 ID、执行状态、验收结果与汇总 |

另开终端。以下 Bash 示例使用 `curl` 提交指令，`plan_only` 设为 `true` 时只规划，不会下发机器人任务。

```bash
API=http://127.0.0.1:18080
curl -sS "$API/health"
curl -i -X POST "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"请把水瓶放入垃圾桶","plan_only":true}'
```

正式执行时省略 `plan_only` 或设为 `false`。下面的 Bash 示例使用 `jq` 自动提取 ID 并轮询到终态。

```bash
API=http://127.0.0.1:18080
reply=$(curl -fsS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"请把水瓶放入垃圾桶"}') &&
id=$(echo "$reply" | jq -er .id) &&
while true; do
  result=$(curl -fsS "$API/tasks/$id") || break
  echo "$result" | jq '{id,status,summary,error,tasks}'
  case "$(echo "$result" | jq -r .status)" in
    planning|running) sleep 1 ;;
    *) break ;;
  esac
done
```

PowerShell 也可以直接提交并查询。

```powershell
$api = 'http://127.0.0.1:18080'
$body = @{ task = '请把水瓶放入垃圾桶' } | ConvertTo-Json
$job = Invoke-RestMethod -Method Post -Uri "$api/tasks" -ContentType 'application/json; charset=utf-8' -Body $body
Invoke-RestMethod -Uri "$api/tasks/$($job.id)" | ConvertTo-Json -Depth 12
```

接收成功立即返回 HTTP 202，响应体包含 `id` 和 `status`，响应头 `Location` 给出查询路径。中心状态从 `planning` 进入 `running`，最终为 `succeeded` 或 `failed`。只规划成功时终态为 `planned`。规划失败时查看 `error`，执行失败时查看 `tasks` 中各节点的错误。服务重启后可通过原 ID 读取归档，中断的任务显示为 `interrupted`，不会自动重发。

中心一次接受一个用户任务，单个 DAG 内仍可多机并行。已有活动任务时返回 409 和 `detail.active_task_id`。无效请求返回 422，未知任务返回 404，模型未配置或无法创建任务记录时返回 503。若提交后连接中断，先查询 `/health` 及任务记录，避免重复下发。仅使用一个服务进程管理同一场景，避免同时用 CLI 执行其他任务。

### 通过命令行单次执行

```bash
# 仅规划，读取实际场景并使用中心模型
python -m central_planner plan "请把水瓶放进垃圾桶" --output bottle.json

# 下发已经查看过的计划
python -m central_planner run --plan-file bottle.json

# 或者一次性规划并执行另一条任务
python -m central_planner run "请把易拉罐放到棕桌上"
```

也可从初始场景用 [单罐入桶示例](examples/stretch.json) 直接测试本地 Agent。该命令会实际下发任务，需要本地 VLM，省去中心 LLM 调用。

```bash
python -m central_planner run --plan-file central_planner/examples/stretch.json
```

上述示例会改变仿真场景。重复实验前检查物体位置，必要时按 [Stretch API 手册](../stretch_vlm_agent/docs/API.md) 重置并等待重置结束。

### 物理结果如何验收

`GET /scene/objects` 提供几何信息。适配器保留可操作物体的 ID、类别、颜色、世界坐标和状态，通过包围盒估计桌面支撑与容器包含关系，放入 `estimated_relations`。这些估计仅用于规划。

Stretch 本地任务的 `succeeded` 表示模型正常回答，回答“没找到”也可能处于该状态。中心规划器对物理任务另做核验。

1. 从 `GET /tasks/{id}` 的步骤提取最后一个机器人动作 ID，确认仿真会话和最后动作没有变化。
2. 读取 `<evidence_dir>/<本地任务 ID>/robot_actions.jsonl`，按会话、动作 ID 和 `skill_id` 匹配该动作后的 `physical_checks`。
3. 目标物体必须已松爪，且 `inside_trash_bin` 为真或目标桌位于 `on_tables` 中。结果与预期相反则失败。记录缺失或无法独立核实时标为 `unverified`，不放行后继节点。
4. 纯观察任务需要本次会话的图像观测和非空回答。验收字段为 `reported`，表示已收到报告，内容准确性仍需人工判断。

`evidence_dir` 可为绝对路径或相对机器人配置文件的路径。若 Stretch 设置了 `AGENT_RUNS_DIR`，需同步调整该项。仅通过远程 HTTP 访问时，需额外挂载对应归档目录才能完成物理验收。

## 4. 模块和调度规则

| 模块 | 责任 |
| --- | --- |
| [models.py](models.py) | Pydantic 数据模型，区分型号、实例、运行状态、场景和任务 |
| [planner.py](planner.py) 与 [prompts/system.md](prompts/system.md) | 读取中心模型配置，构造结构化上下文并解析模型输出 |
| [dag.py](dag.py) | 图校验、单机能力匹配、拓扑排序和就绪集合计算 |
| [scheduler.py](scheduler.py) | 并发派发、轮询、资源互斥、失败传播和结果汇总 |
| [api.py](api.py) | FastAPI 中心任务受理、状态查询和服务生命周期 |
| [adapters/](adapters/) | Stretch HTTP 协议、归档验收、模拟机器人和适配器注册 |
| [__main__.py](__main__.py) | 命令行入口与 HTTP 服务启动 |

节点包含唯一的 `id`、下发给本地 Agent 的完整 `description`、所需技能 `required_skills`、直接依赖 `depends_on`、涉及物体 `objects`、独占资源 `resources` 和预期结果 `expected`。结果包含种类 `kind`、文字说明和适用的 `subject`、`target`。物理动作必须锁定操作物体和目的地，工位、共享通道等其他独占资源也应显式列出。

程序先检查字段、重复 ID、依赖完整性、环路、物体和资源合法性。每个子目标都要有至少一个型号能独立提供全部技能，并支持该结果种类和物体组合。技能语义和自然语言限制供 LLM 参考，程序只强制检查结构化规则，无法证明自然语言描述与所有声明完全一致。

运行中，调度器刷新 `/status`、`/agent/health` 和 `/robot/pose`，只给同一会话的在线空闲机器人分配工作。优先安排可用候选较少的任务，同数按任务 ID 排序。候选机器人选技能总数较少者，再按机器人 ID 决定。派发前同时占用机器人及全部独占资源。任一子任务结束后立即重新调度，无需等待整批完成。

明确失败会阻塞全部后继，独立分支继续运行。HTTP 409 表示本地明确拒收，可以重新选机。已知 ID 的查询遇到瞬时错误最多尝试三次。提交结果不明、监控超时或本地动作仍可能运行时，中心会保留相关机器人与锁至本次运行结束，避免重复下发。锁只在单次中心运行内生效，同一场景请使用一个调度进程。中心超时或手动中断不保证本地 Agent 停止，重试前应核对本地任务和物理状态。

## 5. 调试和运行记录

默认将进度写入标准错误、JSON 结果写入标准输出。每次状态改变时原子更新 `central_planner/runs/<中心任务 ID>.json`，其中 `tasks[子任务 ID]` 记录 `robot_id`、`local_id`、UTC 起止时间、中心状态、本地状态、答复、核验和失败原因。最终 `summary` 按中心状态计数。

| 中心节点状态 | 含义 |
| --- | --- |
| `pending` / `running` | 等待调度或正在执行 |
| `succeeded` | 通过指定验收或取得观察报告 |
| `failed` | 本地失败、物理检查不符或没有可用机器人 |
| `unverified` | 已收到本地答复，但缺少足够验收证据 |
| `unknown` | 无法确认本地执行是否停止 |
| `blocked` | 前置失败，或所需机器人、资源因执行结果未知被保留 |

`run`、`demo` 和 `serve` 支持 `--runs` 指定记录目录，`--poll` 设置轮询间隔，`--wait-timeout` 设置外部机器人不可用等待上限（默认 60 秒），`--task-timeout` 设置每个子任务执行上限（默认 660 秒）。单次执行的退出码 0 表示成功，1 表示此次执行有未成功节点，2 表示参数、配置、规划或初始化错误。

## 6. 接入新机器人

1. 在配置的 `models` 中新增型号。填写描述、适配器名、能力限制，以及每个技能的语义、适用条件和只读属性。在 `outcomes` 中按结果种类声明必须技能 `requires`、可选物体范围 `subjects` 和目标范围 `targets`。省略 `targets` 表示该种结果无需目的地。
2. 在 `robots` 中添加实例。每台实例使用唯一的 `id` 和本地 Agent 地址 `url`，通过 `model` 复用同一型号。多台设备必须共享同一场景、会话标识、物体 ID 和坐标系。`scene_source` 指定场景快照来源。额外独占设施列在顶层 `resources`。
3. 复用兼容的适配器，或在 `adapters/` 按 [Adapter 协议](adapters/__init__.py) 实现 `scene`、`state`、`submit`、`poll` 和 `verify`，并在 [registry.py](adapters/registry.py) 中注册。由适配器归一化本地状态和验收证据。只有明确未受理时才能抛出 `Busy` 或 `Rejected`。无法确认底层动作已停止时应设置 `execution_uncertain=True`。
4. 先用模拟场景和接口测试验证能力匹配、并行与互斥，再接入实际仿真。当前仓库的 Stretch 服务每个进程只控制一台机器人。复制同一个服务的地址不会生成第二台机器人。
