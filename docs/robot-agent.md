# 机器人 Agent 架构与接口

首次接入请阅读[新增机器人型号的 VLM Agent](add-robot-vlm-agent.md)，其中包含完整的配置、提示词、工具和验证命令。

在仓库根目录运行多机服务时，中心为每个机器人 ID 创建一个 [VLMWorker](../robot_agent/worker.py)。公共逻辑位于 [robot_agent/](../robot_agent/)，各型号插件位于 [robot_agents/](../robot_agents/)。型号插件提供提示词、动作签名、可见反馈和仿真适配器工厂。两台同型号机器人共享插件定义，各自持有相机、工作区、任务上下文和执行队列。

## 从哪里开始改

| 目标 | 修改位置 |
| --- | --- |
| 再放一台已有型号的机器人 | 在场景 YAML 的 `robots` 增加实例，指定独立的 `id`、出生位置和可选的 `workspace` |
| 修改某型号的本体和传感器说明 | 修改对应的 [Stretch 提示词](../robot_agents/stretch_vlm_agent/agent/prompts/assigned.md) 或 [Franka 提示词](../robot_agents/franka_vlm_agent/agent/prompts/assigned.md) |
| 调整工具说明、可用子集和数值范围 | 修改 `configs/robot_types/<type>/skills.yaml`，同时检查物理控制器的安全范围 |
| 新增物理动作 | 在型号的 `plugin.py` 声明签名，在 `skills.yaml` 暴露工具，在适配器 `execute_skill` 实现动作 |
| 修改所有机器人的工具循环、取消和上报 | [loop.py](../robot_agent/loop.py) 和 [worker.py](../robot_agent/worker.py) |
| 修改模型通信、相机请求或归档 | [model_transport.py](../robot_agent/model_transport.py)、[robot_client.py](../robot_agent/robot_client.py)、[archive.py](../robot_agent/archive.py) |
| 修改仿真队列、同步步进、场景复位 | [fleet.py](../behavior_runtime/sim/fleet.py)、[world.py](../behavior_runtime/sim/world.py)、[reset_scene.py](../behavior_runtime/sim/reset_scene.py) |

## 一次任务如何执行

1. [load_scene](../behavior_runtime/config.py) 按实例的 `type` 加载型号目录里的 `robot.yaml`、`skills.yaml`。根据 `implementation.controller` 选择 `robot_agents.<controller>_vlm_agent.plugin` 中的 `PLUGIN`。同一控制器可供多个型号配置复用。插件属于受信任的项目代码，场景文件只选择已安装的型号。
2. [技能校验](../robot_agent/skills.py) 在启动前检查工具名、参数名、物体角色、必填项和数值范围。中心规划器读取场景和型号能力，Worker 根据实例工作区生成工具。缺少可选物体时会移除相关参数，缺少必需物体时会隐藏对应工具。
3. [运行时](../behavior_runtime/runtime.py) 为每个实例创建 Worker。节点就绪后，运行时下发子任务描述和直接前驱结果。每次派单独立创建会话消息、动作客户端和 `report_task_result` 工具，附带当前 `task_id`。型号提示词仅说明本体、传感器和能力边界。
4. Worker 读取配置的所有 RGB 相机，调用 VLM，校验工具参数并提交一个动作。仿真端再次执行相同的参数校验，检查工作区、物体占用和夹持状态。[执行器](../behavior_runtime/sim/executor.py) 驱动适配器逐帧生成命令，所有机器人共用一个物理时钟。动作完成后，模型只看到允许公开的反馈字段和新画面。
5. Worker 校验上报身份、终态、摘要、失败原因和证据引用。调度器依据有效的成功上报释放后继节点。可通过[任务终态快照](scenes.md#snapshot)和动作轨迹核对实际结果。

## 无记忆基线的输入边界

| 接收方 | 可以看到 | 过滤的内容 |
| --- | --- | --- |
| 中心规划器 | 用户指令、物体 ID、名称、角色、类别、尺寸、当前位姿和关系，机器人位姿、工作区、设备关联、可用技能和参数 | 场景、物品和机器人实例的自由描述，仿真原始配置、标牌颜色、动作历史、调试状态和评测条件 |
| 机器人模型 | 含物体 ID 的子任务描述、直接前驱摘要与读数、本机能力、工具参数、相机图像及获准公开的工具结果 | 其他节点的任务、整张 DAG、其他机器人的内部状态和场景解法 |
| 机器人适配器 | 本机标定、控制和物理安全所需状态 | 适配器不接收评测目标或标准动作流程 |

`SceneCatalog.context` 标记世界坐标系、仿真帧号和观测来源。`dimensions_m` 优先取世界坐标系下轴对齐包围盒的边长，缺测时才使用明确配置的包围盒或立方体尺寸。缺少当前位姿或关系时保留未知状态，不用初始值冒充观测。`held_by` 为 `null` 时需结合是否有实时观测解读。场景 YAML 出现 `checkpoints` 将在加载时失败。

型号配置的 `description`、`limitations` 和工具参数说明会进入模型请求。只填写可验证的物理属性、能力边界和参数语义。场景分工、建议顺序、成功轨迹、参考 DAG 和评测规则均不属于型号信息。Worker 从实例可用工具中自主选择。

## 子任务描述与物体 ID

规划器的 DAG 节点只包含 `id`、`robot_id`、`description` 和 `depends_on`。提示词要求规划器在 `description` 里用“名称（物体 ID）”标注涉及的物品、容器和位置。即使标注缺失或有误，Worker 也会将原文传给机器人，并附上直接前驱的结果摘要。物体标注警告只写入规划记录，工具参数依然受实际场景和本机能力约束。其首条用户消息示例如下。

```json
{
  "description": "将易拉罐（can）放入垃圾桶（trash_bin）。",
  "dependency_results": {}
}
```

模型调用涉及物体的工具时，使用描述中括号内的 ID，并遵守该工具参数允许的枚举值。用户消息不附加场景快照或操作步骤。模型依据本机相机、前序结果和技能反馈判断现场状态。完整的物体位置与关系保留在规划器输入及实验归档中。

## 终态、证据与恢复

模型用 `report_task_result` 单独结束本次派单。例如，无法从相机画面确认目标时可以提交以下参数。

```json
{
  "task_id": "本次派单的 task_id",
  "status": "unconfirmed",
  "summary": "相机只拍到物体外侧",
  "failure_reason": "目标区域被遮挡",
  "evidence_refs": ["observation:1"]
}
```

- `status` 接受 `succeeded`、`failed`、`unconfirmed`。兼容旧的布尔 `success`，同时提供两者时必须一致。`summary` 必填，失败或无法确认时须写 `failure_reason`。
- `observation:N` 标识本次派单采集的相机观测，`tool:N` 对应第 N 次模型决策的单工具反馈。引用必须在本次派单中实际存在。成功报告至少有一条有效观测或成功工具记录，未提供时 Worker 关联最近一条。关联只能说明该记录存在，不能独立证明摘要内容真实。
- 已确定失败的工具可让模型在当前节点内重新决策。`max_local_retries` 限制恢复次数，事件 `local_recovery` 和 `local_recovery_exhausted` 分别记录恢复和耗尽。`local_retries` 统计实际进入恢复决策后的工具尝试。超过上限后，只允许上报失败或无法确认。总步数和节点超时仍生效。
- 物理动作提交或执行结果不明时返回 `unknown`，停止继续操作。`unconfirmed` 表示本次操作已结束，但目标尚未得到证实。两者都不能直接放行后继节点。

## 核对模型实际输入

每次派单在 `records/runs/<run_id>/tasks/<task_id>/` 下归档。`task.json` 是调度器下发的完整记录，模型实际看到的内容以 `messages.jsonl` 和 `requests.jsonl` 为准。后者按决策保存模型参数、当轮完整工具定义、消息条数及仍可见的图片消息序号。按 `message_count` 取消息前缀，只有 `visible_image_messages` 中的序号使用 `images/` 中的文件，其他图片块替换成 `image_placeholder`。密钥和推理私有字段不参与还原。

```bash
cd /home/yousatech/behavior
DIR="records/runs/$RUN_ID/tasks/$TASK_ID"
jq -c '{step,model,message_count,visible_image_messages,tools:[.tools[].function.name]}' "$DIR/requests.jsonl"
jq 'select(.seq == 2) | .content | fromjson' "$DIR/messages.jsonl"
```

## 工具和仿真协议

当前参数支持 `number` 和 `object_ref`。引用物体时在 YAML 和插件中声明相同的角色，例如 `surface`、`graspable`、`navigation_station` 或 `container`，具体 ID 来自场景。可选参数在 `ToolSpec.optional` 声明，最少参数数目使用 `min_parameters`，参见 [Stretch 的 look](../robot_agents/stretch_vlm_agent/plugin.py)。

`workspace.reachable_surfaces` 表示标定覆盖的操作表面。`workspace.bindings` 将适配器所需的设备关联到物体 ID，键名和角色由插件的 `binding_roles` 声明。绑定的导航站和容器也会限制对应参数的可选 ID。绑定不规定使用次序。

`get_robot_pose` 只返回位姿、航向、采样编号和时间。仿真动作反馈根据 `feedback_fields` 筛选。即使模拟器的原始状态含有标牌读数或物体清单，位姿工具也不转发这些字段。

将 Isaac Sim、OmniGibson 和运动学依赖放在适配器侧，延迟到仿真进程创建实例时导入。控制进程和场景检查只加载插件声明。不要在共享插件内保存具体机器人的关节状态、任务 ID 或图像。

`observe` 和 `get_robot_pose` 是公共客户端工具，可按需写进 `skills.yaml`，无需在插件中重复声明。`report_task_result` 由系统独占。对接现有搬运逻辑时，直接从公共插件模块导入 `PICK`、`NAVIGATE`、`PLACE_ON` 三个签名，沿用 `pick(target)`、`navigate(target)`、`place_on(object, target)` 的参数含义。新动作可以有独立的名称和参数，参见[接入示例中的夹持检查工具](add-robot-vlm-agent.md#4-实现工具)。

### 仿真适配器

参考 [固定机械臂](../robot_agents/franka_vlm_agent/robot/adapter.py) 和 [移动机器人](../robot_agents/stretch_vlm_agent/robot/adapter.py)。

| 接口 | 约定 |
| --- | --- |
| `robot`、`robot_id`、`step_count`、`phase`、`current_skill`、`current_skill_id` | 保存本实例的机器人对象和执行状态 |
| `execute_skill(skill, arguments)` | 接收校验后的参数字典。生成器每次 `yield` 一帧控制命令，完成时 `return` 可序列化的反馈字典。失败抛出异常。不要自行调用 `env.step` |
| `command()`、`hold_command()` | 返回空闲指令和停止指令。停止时应保持安全夹持状态 |
| `after_step()` | 递增 `step_count`，返回可记录的传感器和控制观测 |
| `base_pose()`、`holding(obj)` | 返回世界坐标与航向，以及是否夹持指定物品。固定机器人返回固定基座位姿，无夹爪时返回 `False` |
| `capture_controls()`、`restore_controls(state)`、`controls_idle()` | 快照、恢复控制器目标，检查复位后是否安全空闲 |
| `base_velocity_xy(yaw)` | 移动底盘提供世界坐标系平面速度，用于近距停车 |
| `is_retracted()` | 可选，提供机械臂是否处于停放姿态的观测 |

## 运行入口

单机和多机统一使用仓库根目录的 [behavior.sh](../behavior.sh)。旧单机脚本和独立 Agent HTTP 服务已移除。仓库根目录的 `.env` 通过 `PLANNER_*` 配置中心规划器，通过 `VLM_*` 配置所有型号共享的机器人模型。修改后需重启服务，详见[模型配置](../README.md#模型配置)。历史归档保留原位。新任务的消息和仿真轨迹按 [README](../README.md#调度和追溯) 中的目录保存。

## 模型请求排查

- 规划成功但机器人报 `VLM 连接失败（ConnectError）` 时，先核对 `VLM_BASE_URL` 和 `VLM_TRUST_ENV`。两端默认直连。若机器人单独启用环境代理，检查启动控制器的终端是否导出了可用的代理地址，以及 `NO_PROXY` 是否包含需要直连的域名。
- 规划耗时较长时，查看 `records/runs/<run_id>/planning/prompt.json` 中实际发送的思考参数，以及 `model_response.json` 的 `usage.completion_tokens_details.reasoning_tokens`（模型服务提供时）。`PLANNER_THINKING=auto` 会沿用服务默认值，服务可能默认开启思考。需要关闭时设为 `disabled`。调整机器人每轮决策则使用 `VLM_THINKING`。
