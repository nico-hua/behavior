# 新增机器人型号的 VLM Agent

适用于从仓库根目录启动的 `behavior_runtime`。以一次可验证的接入为例，给现有 Franka 增加一个只读型号 `panda_check`，让用户可以问「检查夹爪是否正拿着水瓶」。工具读取仿真中的夹持状态，模型根据反馈回答。这个例子复用已经标定的 Panda 关节和相机，不需要先调试一套新硬件。

| 需求 | 应改动的文件 |
| --- | --- |
| 再启动一台已有型号的机器人 | 只改场景 YAML，新增独立的 `id` 和出生位姿 |
| 已有控制器支持所需动作，只想限制工具范围 | 新建型号配置，沿用原 `controller`，在 `skills.yaml` 只列允许的工具 |
| 新增提示词或自定义工具 | 增加型号插件和提示词。新增物理能力时再扩展适配器 |
| 全新机器人本体 | 在上述基础上配置真实资产、控制器、传感器，按第 6 节实现适配器 |

中心按实例创建 [VLMWorker](../robot_agent/worker.py)。无需复制 VLM 推理循环、部署单独的 Agent 服务或修改中心注册表。[架构与公共接口](robot-agent.md) 中列出了各模块职责。

## 1. 确定名称和目录

在 Linux 服务器仓库根目录工作。以下示例使用四个不同的标识。

| 字段 | 示例 | 用途 |
| --- | --- | --- |
| 场景的 `robots[].id` | `arm_check` | 一个机器人实例，DAG、API 和轨迹都用它 |
| 场景的 `robots[].type` | `panda_check` | 加载 `configs/robot_types/panda_check/` |
| 型号的 `implementation.controller` | `panda_check` | 导入 `robot_agents.panda_check_vlm_agent.plugin` 中的 `PLUGIN` |
| 型号的 `simulation.model` | `franka` | OmniGibson 的实际机器人模型 |

`controller` 使用小写字母开头，只包含小写字母、数字和下划线。`agent: vlm` 可省略。先确认示例目录和场景名未被使用。下面的初始化命令会创建新文件。

```bash
cd /home/yousatech/behavior
conda activate behavior
mkdir -p configs/robot_types/panda_check
mkdir -p robot_agents/panda_check_vlm_agent/{agent/prompts,robot}
touch robot_agents/panda_check_vlm_agent/{,agent/,robot/}__init__.py
```

## 2. 创建型号配置和测试场景

从 [Franka 的 robot.yaml](../configs/robot_types/franka/robot.yaml) 继承实际的关节初值、控制器、相机和模型。复制高架场景，保留固定臂原来的安装位姿，只在新场景中移除第二台机器人，便于单独验收。使用仓库的 `read_yaml` 读取场景，避免把物体关系字段 `on` 解析为布尔值。

```bash
python -B - <<'PY'
from pathlib import Path
import yaml
from behavior_runtime.config import read_yaml

def write_new(path, data):
    with Path(path).open("x", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)

profile = read_yaml(Path("configs/robot_types/franka/robot.yaml"))
profile.update(type="panda_check", description="固定式 Panda 夹持状态检查臂",
               implementation={"controller": "panda_check", "agent": "vlm"})
write_new("configs/robot_types/panda_check/robot.yaml", profile)

scene = read_yaml(Path("configs/scenes/high_shelf_transfer.yaml"))
scene["scene"].update(id="panda_check_demo", description="带高架和两张桌子的固定臂工作区")
arm = next(r for r in scene["robots"] if r["id"] == "franka_1")
arm.update(id="arm_check", type="panda_check")
scene["robots"] = [arm]
write_new("configs/scenes/panda_check_demo.yaml", scene)
PY
```

新建 **`configs/robot_types/panda_check/skills.yaml`**。这里只描述模型能调用的工具、参数范围、测量语义和本体约束。技能说明会同时用于规划和执行，不写场景 ID、演示任务或建议步骤。`target` 使用场景中的物体 ID，公共框架会将其限制为具有 `graspable` 角色的物体。

```yaml
robot_type: panda_check
limitations:
  - 固定底座。仅检查夹持状态，不能移动、抓取或放置物体。
skills:
  observe:
    description: 获取腕部相机的最新图像。
    parameters: {}
    read_only: true
  inspect_grasp:
    description: 查询夹爪当前是否夹住了指定物品，不改变关节目标。
    read_only: true
    parameters:
      target:
        type: object_ref
        role: graspable
        required: true
        description: 要检查的物体 ID。
```

## 3. 声明插件和提示词

新建 **`robot_agents/panda_check_vlm_agent/plugin.py`**。配置检查和控制进程都会导入该文件。将依赖 OmniGibson 的导入放到工厂函数内，等仿真启动后再加载。

```python
from pathlib import Path

from robot_agent.plugin import RobotPlugin, ToolSpec


def create_adapter(env, robot, scene):
    from .robot.adapter import CheckAdapter
    return CheckAdapter(env, robot, scene)


PLUGIN = RobotPlugin(
    prompt=Path(__file__).parent / "agent/prompts/assigned.md",
    create_adapter=create_adapter,
    tools={"inspect_grasp": ToolSpec({"target": "graspable"})},
    feedback_fields=("held_object", "matches_target"),
)
```

`tools` 是控制器真正支持的动作签名，`skills.yaml` 决定当前型号公开其中哪些动作。两处的名称、参数、角色和必填约束必须一致。模型只能看到 `feedback_fields` 列出的反馈键。

- `observe` 和 `get_robot_pose` 由公共客户端处理，按需加入 YAML。不要在插件内重新定义。
- `report_task_result` 由 Worker 按当前 `task_id` 注入。禁止在插件或 YAML 中声明。
- 搬运和导航可直接从 [robot_agent.plugin](../robot_agent/plugin.py) 导入 `PICK`、`PLACE_ON` 和 `NAVIGATE`，分别对应 `pick(target)`、`place_on(object, target)` 和 `navigate(target)`。
- 数值参数在 `ToolSpec` 中写 `"number"`，在 YAML 中填写 `minimum` 和 `maximum`。部分参数可选时，同时设置 `optional`、`required: false` 和适当的 `min_parameters`。参考 [Stretch 插件](../robot_agents/stretch_vlm_agent/plugin.py) 与 [look 技能配置](../configs/robot_types/stretch/skills.yaml)。

新建 **`robot_agents/panda_check_vlm_agent/agent/prompts/assigned.md`**。提示词只写本体和传感器事实。由模型依据当前节点目标决定是否调用工具、调用顺序和次数。

```markdown
你控制一台固定式 Panda 检查臂，配有腕部 RGB 相机和夹爪状态传感器。
held_object 是夹持物体的 ID，空夹爪对应 null。matches_target 表示是否夹住查询的物体。
```

公共框架会追加本机工作区、任务 ID 和统一上报要求。派单消息仅包含 `description` 和 `dependency_results`。规划器以[名称（物体 ID）](robot-agent.md#子任务描述与物体-id)的形式在描述中指明实体，工具的 `object_ref` 参数使用场景物体 ID，调用时以该实例允许的枚举值为准。每轮只能调用一个工具。`report_task_result` 的三种终态、证据引用和兼容字段见[终态、证据与恢复](robot-agent.md#终态证据与恢复)。

### 可选的硬件绑定

如果某型号需要标定的固定设备，在插件 `RobotPlugin(...)` 中声明 `binding_roles`，并在每个实例的 `workspace.bindings` 中提供物体 ID。示例中的检查臂无此需求，可省略。下面是现有货运底盘的关联方式。

```python
binding_roles={"tray": "surface", "stations": "navigation_station[]"}
```

```yaml
workspace:
  reachable_surfaces: []
  bindings:
    tray: freight_1_tray
    stations: [dock_a, dock_b]
```

`[]` 后缀表示非空且无重复的 ID 列表。加载时校验键名、引用、角色和单值或列表形态。适配器从 `scene.robots[self.robot_id]["workspace"]["bindings"]` 取设备引用。只记录实际安装的载具、测量对象和标定站点，避免在适配器中写死场景的物体 ID 或任务分配。

## 4. 实现工具

新建 **`robot_agents/panda_check_vlm_agent/robot/adapter.py`**。示例继承 [FrankaAdapter](../robot_agents/franka_vlm_agent/robot/adapter.py)，复用相机、关节控制、复位和真实夹持检测。

```python
from robot_agents.franka_vlm_agent.robot.adapter import FrankaAdapter


class CheckAdapter(FrankaAdapter):
    def execute_skill(self, skill, arguments):
        if skill != "inspect_grasp":
            raise ValueError(f"Unsupported action: {skill}")
        return self.inspect_grasp(arguments["target"])

    def inspect_grasp(self, target):
        self.phase = "inspect_grasp"
        yield self.command()
        held = self.status()["held_object"]
        return {"held_object": held, "matches_target": held == target}
```

`execute_skill` 返回生成器。这里保持当前控制目标一帧，随后读取最新状态。`read_only: true` 描述工具语义，实际行为由适配器保证。自定义工具仍会经过仿真队列。每帧只 `yield` 控制命令，公共时钟统一调用 `env.step`。动作成功时 `return` 可序列化的字典，失败时抛出包含原因的异常。

## 5. 验证并运行

先在不启动 GPU 仿真的情况下检查 YAML、插件、工具列表和参数。预期只暴露 `observe` 和 `inspect_grasp`，后者允许 `water_bottle`。

```bash
python -B -m behavior_runtime check --scene configs/scenes/panda_check_demo.yaml
python -B - <<'PY'
from behavior_runtime.config import load_scene
from behavior_runtime.runtime import make_workers
from robot_agent.skills import validate_action

scene = load_scene("configs/scenes/panda_check_demo.yaml")
worker = make_workers(scene, None, "http://127.0.0.1:18765")["arm_check"]
names = [item["function"]["name"] for item in worker.tools]
assert set(names) == {"observe", "inspect_grasp"}
print(worker.cameras, names)
print(validate_action(scene, "panda_check", "inspect_grasp",
                      {"target": "water_bottle"}, robot_id="arm_check"))
PY
python -B -m unittest tests.test_robot_plugin tests.test_projection
```

下列命令用 curl 和 jq 发送请求、读取结果。参考 [.env.example](../.env.example) 在仓库根目录的 `.env` 中分别配置中心规划器的 `PLANNER_*` 和机器人模型的 `VLM_*`。新增型号复用机器人模型，无需在型号目录创建密钥文件。修改[模型配置](../README.md#模型配置)后需重启服务。

启动前先运行 `bash behavior.sh status`。若有正在运行的场景，先查看 `/health` 的 `busy` 和 `active_task_id`。确认可以结束旧会话后运行 `bash behavior.sh stop`，等待进程停止。重复执行 `start` 不会替换现有场景。

```bash
bash behavior.sh start --scene configs/scenes/panda_check_demo.yaml
API=http://127.0.0.1:18080
SIM=http://127.0.0.1:18765
curl -fsS "$API/health" | jq '{ready,scene_id,busy}'
curl -fsS "$API/robots" | jq '.arm_check'
```

等待 `ready=true`，核对场景为 `panda_check_demo`。没有其他任务时先直接测试相机和工具。

```bash
ROBOT="$SIM/robots/arm_check"
curl -fsS "$ROBOT/cameras/wrist" -o /tmp/panda-check-wrist.jpg
ACTION_ID=$(curl -fsS "$ROBOT/actions" -H 'Content-Type: application/json' \
  -d '{"skill":"inspect_grasp","target":"water_bottle"}' | jq -er '.id')
curl -fsS "$ROBOT/actions/$ACTION_ID" | jq '{status,feedback:.result.api_result,error}'
```

如果仍是 `queued` 或 `running`，重复最后一条查询即可。初始场景中水瓶在高架上，期望 `status=succeeded`、`held_object=null`、`matches_target=false`。再验证完整的规划、调用和上报过程。

```bash
RUN_ID=$(curl -fsS "$API/tasks" -H 'Content-Type: application/json' \
  -d '{"task":"请 arm_check 检查夹爪目前是否夹着水瓶 water_bottle，并报告结果。"}' \
  | jq -er '.id')
curl -fsS "$API/tasks/$RUN_ID" | jq '{status,tasks,error}'
curl -fsS "$API/tasks/$RUN_ID" | jq '.plan.tasks[] | {id,robot_id,description,depends_on}'
curl -fsS "$API/tasks/$RUN_ID/events" | jq '.events[] | select(.event=="tool_call" or .event=="task_report")'
```

等待任务终态后，检查模型是否选择了 `inspect_grasp`，区分相机判断和传感器测量，并把上报摘要与实际夹持状态对照。若需验证特定工具，请使用上面的直接调用，不要将调用顺序写进提示词。日志与图像在 `records/runs/<RUN_ID>/tasks/<task_id>/`，对应的 `simulation/` 目录下有动作、轨迹和物理状态。更多命令见 [API 手册](api.md)。

## 6. 换成全新机器人本体

当新型号的关节、传感器或控制方式不兼容 Franka 时，按下列顺序替换示例的硬件相关部分。

1. 先确认目标模型和资产能在 OmniGibson 加载。改写 `robot.yaml` 的 `simulation.model`、关节初值、底座类型、夹爪模式和控制器配置。设置至少一路 RGB 相机，`cameras.<名称>.link` 必须能解析到 `<机器人 ID>:<link>:Camera:0`。
2. 实现独立适配器，构造函数接收 `env, robot, scene`。按实际关节索引和控制器输出维度实现 `command`、`hold_command`、`after_step`、`base_pose` 和 `holding`。每个实例独立保存控制目标。完整方法清单见[仿真适配器协议](robot-agent.md#仿真适配器)。
3. 实现 `capture_controls`、`restore_controls`、`controls_idle`，验证复位后关节目标、夹爪和底盘恢复到安全初态。移动机器人需要提供 `base_velocity_xy(yaw)`。如需提供机械臂停放姿态的观测，可实现 `is_retracted()`。
4. 先测试空闲保持、相机、单步控制、停止与复位，再逐项开放导航和取放工具。核对 `tasks/<task_id>/messages.jsonl` 的首条用户消息，确认子任务描述中的物体 ID 能用于相应工具。再对照[任务终态快照](scenes.md#snapshot)核对物体关系与夹持状态。
5. 增加型号测试，验证非法目标、越界参数、动作失败、取消和反馈字段。参考[第三型号测试](../tests/test_robot_plugin.py)、[固定臂测试](../tests/test_franka_worker.py)和[移动底盘测试](../tests/test_stretch_base_control.py)。在 Linux 上执行 `python -B -m unittest discover -s tests -t .`。

| 现象 | 优先检查 |
| --- | --- |
| 找不到插件 | `controller`、包名、`plugin.py` 和导出的 `PLUGIN` 是否一致 |
| 工具未出现在列表 | YAML 中是否启用该工具，目标角色是否存在，实例工作区是否覆盖目标 |
| 工具执行成功但模型看不到结果 | 生成器是否 `return` 字典，返回键是否在 `feedback_fields` 中 |
| 首帧不可用 | 传感器名称、RGB 模态和配置的 `link` 是否一致 |
| 收到普通文字但任务未成功 | 检查模型工具调用能力、上报的 `task_id`、`status`、证据引用和非空 `summary` |
