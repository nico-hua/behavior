# 多机器人中心规划 Agent

> 本文保留旧版独立规划器的离线示例。当前仿真使用 [behavior_runtime](../README.md)，新增机器人请看[接入教程](../docs/add-robot-vlm-agent.md)。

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

独立规划器命令默认从仓库根目录的 `.env` 读取 `PLANNER_*`。首次部署可参考 [.env.example](../.env.example)。以下仅展示规划器部分，请保留同一文件中的机器人配置，切勿提交密钥。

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

中心模型使用 OpenAI Python SDK 的 `AsyncOpenAI` 和 Chat Completions 接口。模型只需理解文本和输出 JSON，无需视觉或工具调用能力。更换兼容厂商时修改根地址、模型名和密钥即可。独立命令可用 `--env-file 路径` 选择配置文件，同名 `PLANNER_*` 进程环境变量优先。统一仿真服务从同一文件分别读取 `PLANNER_*` 和 `VLM_*`，修改后需重启，详见[模型配置](../README.md#模型配置)。

配好模型后，可以先使用模拟数据检验自然语言规划，再执行保存的计划。

```bash
python -m central_planner plan "把水瓶放进回收桶，把易拉罐放上托盘，搬完后报告它们的位置" --config central_planner/examples/simulated.json --output plan.json
python -m central_planner run --config central_planner/examples/simulated.json --plan-file plan.json
```

- `plan` 只读场景、查询机器人状态、生成和显示已校验的 JSON DAG，绝不会提交本地任务。
- `run "自然语言指令"` 生成计划并直接执行。
- `--plan-file` 与自然语言参数二选一。加载已有计划时跳过中心模型调用，重新读取现场数据并校验所有节点。计划文件只保存 DAG，使用文件执行时归档会注明来源文件名。
- 无法解析的输出、截断的回答、空计划和不合法的计划都会终止流程。没有自动重规划。

## 3. 在仿真中执行任务

Stretch 旧单机 HTTP 服务已移除。实际仿真请从仓库根目录运行统一服务。单机和多机使用同一条启动命令，通过场景配置选择机器人。

~~~bash
conda activate behavior
bash behavior.sh start --scene configs/scenes/rs_int.yaml
curl -fsS http://127.0.0.1:18080/health
~~~

就绪后，通过[中心接口](../docs/api.md)提交任务和读取结果。实际运行的 DAG 由 [fleet.py](fleet.py) 生成，由 [fleet_scheduler.py](fleet_scheduler.py) 调度。下文的旧版独立规划器仍可用于离线演示，其 HTTP 适配器需要另行提供兼容的外部服务。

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

统一运行时使用型号插件。详见[开发步骤与完整示例](../docs/add-robot-vlm-agent.md)。
