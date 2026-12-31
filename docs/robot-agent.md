# 机器人 Agent 架构与接口

首次接入请阅读[新增机器人型号的 VLM Agent](add-robot-vlm-agent.md)，其中包含完整的配置、提示词、工具和验证命令。

在仓库根目录运行多机服务时，中心为每个机器人 ID 创建一个 [VLMWorker](../robot_agent/worker.py)。公共逻辑位于 [robot_agent/](../robot_agent/)，各型号插件位于 [robot_agents/](../robot_agents/)。型号插件提供提示词、动作签名、可见反馈和仿真适配器工厂。两台同型号机器人共享插件定义，各自持有相机、工作区、任务上下文和执行队列。

## 从哪里开始改

| 目标 | 修改位置 |
| --- | --- |
| 再放一台已有型号的机器人 | 在场景 YAML 的 `robots` 增加实例，指定独立的 `id`、出生位置和可选的 `workspace` |
| 修改某型号的操作策略 | 修改对应的 [Stretch 提示词](../robot_agents/stretch_vlm_agent/agent/prompts/assigned.md) 或 [Franka 提示词](../robot_agents/franka_vlm_agent/agent/prompts/assigned.md) |
| 调整工具说明、可用子集和数值范围 | 修改 `configs/robot_types/<type>/skills.yaml`，同时检查物理控制器的安全范围 |
| 新增物理动作 | 在型号的 `plugin.py` 声明签名，在 `skills.yaml` 暴露工具，在适配器 `execute_skill` 实现动作 |
| 修改所有机器人的工具循环、取消和上报 | [loop.py](../robot_agent/loop.py) 和 [worker.py](../robot_agent/worker.py) |
| 修改模型通信、相机请求或归档 | [model_transport.py](../robot_agent/model_transport.py)、[robot_client.py](../robot_agent/robot_client.py)、[archive.py](../robot_agent/archive.py) |
| 修改仿真队列、同步步进、场景复位 | [fleet.py](../behavior_runtime/sim/fleet.py)、[world.py](../behavior_runtime/sim/world.py)、[reset_scene.py](../behavior_runtime/sim/reset_scene.py) |

## 一次任务如何执行

1. [load_scene](../behavior_runtime/config.py) 按实例的 `type` 加载型号目录里的 `robot.yaml`、`skills.yaml`。根据 `implementation.controller` 选择 `robot_agents.<controller>_vlm_agent.plugin` 中的 `PLUGIN`。同一控制器可供多个型号配置复用。插件属于受信任的项目代码，场景文件只选择已安装的型号。
2. [技能校验](../robot_agent/skills.py) 在启动前检查工具名、参数名、物体角色、必填项和数值范围。中心规划器读取场景和型号能力，Worker 根据实例工作区生成工具。缺少可选物体时会移除相关参数，缺少必需物体时会隐藏对应工具。
3. [运行时](../behavior_runtime/runtime.py) 为每个实例创建 Worker。每个 DAG 节点开始时独立创建会话消息、动作客户端和 `report_task_result` 工具，附带当前 `task_id`。型号提示词只需描述自身的操作能力、限制和成功判据。任务身份、上报格式、前置结果和场景信息由公共代码注入。
4. Worker 读取配置的所有 RGB 相机，调用 VLM，校验工具参数并提交一个动作。仿真端再次执行相同的参数校验，检查工作区、物体占用和夹持状态。[执行器](../behavior_runtime/sim/executor.py) 驱动适配器逐帧生成命令，所有机器人共用一个物理时钟。动作完成后，模型只看到允许公开的反馈字段和新画面。
5. Worker 校验上报的任务 ID、成功标记、摘要和失败原因。声明了 `placement` 的节点还需要通过中心的[物理放置校验](../behavior_runtime/placement.py)。成功后才会放行依赖节点。动作结果不确定时不自动重发。

## 工具和仿真协议

当前参数支持 `number` 和 `object_ref`。引用物体时在 YAML 和插件中声明相同的角色，例如 `surface`、`graspable`、`navigation_station` 或 `container`，具体 ID 来自场景。可选参数在 `ToolSpec.optional` 声明，最少参数数目使用 `min_parameters`，参见 [Stretch 的 look](../robot_agents/stretch_vlm_agent/plugin.py)。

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
| `is_retracted()` | 需要撤臂校验的型号提供该方法 |

## 运行入口

单机和多机统一使用仓库根目录的 [behavior.sh](../behavior.sh)。旧单机脚本和独立 Agent HTTP 服务已移除。仓库根目录的 `.env` 通过 `PLANNER_*` 配置中心规划器，通过 `VLM_*` 配置所有型号共享的机器人模型。修改后需重启服务，详见[模型配置](../README.md#模型配置)。历史归档保留原位。新任务的消息和仿真轨迹按 [README](../README.md#调度和追溯) 中的目录保存。

## 模型请求排查

- 规划成功但机器人报 `VLM 连接失败（ConnectError）` 时，先核对 `VLM_BASE_URL` 和 `VLM_TRUST_ENV`。两端默认直连。若机器人单独启用环境代理，检查启动控制器的终端是否导出了可用的代理地址，以及 `NO_PROXY` 是否包含需要直连的域名。
- 规划耗时较长时，查看 `records/runs/<run_id>/planning/prompt.json` 中实际发送的思考参数，以及 `model_response.json` 的 `usage.completion_tokens_details.reasoning_tokens`（模型服务提供时）。`PLANNER_THINKING=auto` 会沿用服务默认值，服务可能默认开启思考。需要关闭时设为 `disabled`。调整机器人每轮决策则使用 `VLM_THINKING`。
