# Franka Panda VLM Agent · 固定臂交接

Franka 从高架侧面取物，直立放到交接桌、备料台或 Freight 的货盘上。下游机器人需要等它松爪并撤臂后才能进入操作区。

<p align="center">
  <img src="../../docs/assets/robots/FrankaPanda.png" width="300" alt="白色 Franka Panda 七轴固定机械臂，深灰色关节外壳，末端为平行双指夹爪">
  <br>
  <sub>图源：<a href="https://github.com/StanfordVL/BEHAVIOR-1K/blob/26f2c7ef7b9cf96bd0414f81e1e751e493762779/docs/assets/robots/FrankaPanda.png">StanfordVL / BEHAVIOR-1K</a> · OmniGibson 模型</sub>
</p>

## 外观与硬件

Panda 的白色臂段由深灰色关节连接，末端装有平行双指夹爪。底座固定在支架上，观察角度随手腕改变。

| 部件 | 本项目中的仿真配置 |
| --- | --- |
| 底座 | 固定安装，`fixed_base: true`。各实例通过 `workspace.reachable_surfaces` 声明可达台面。 |
| 机械臂 | 7 个旋转关节。控制器根据 Panda URDF 求解侧抓位姿，在关节限位内插值。 |
| 末端 | `end_effector: gripper`，双指开合控制，`sticky` 抓取模式。当前侧抓程序会拒绝世界坐标系 Y 向包围盒尺寸超过 79 mm 的物品。 |
| 相机 | 1 路腕部 RGB，`wrist` 对应 `eef_link`，分辨率 640 × 480。撤臂后目标可能离开画面。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 保持机械臂姿态，读取最新腕部图像。动作后已有画面时通常无需重复调用。 |
| `get_robot_pose()` | 读取固定底座的世界位置、姿态四元数和航向。 |
| `get_gripper_state()` | 查询夹持物 `held_object`、张爪状态 `gripper_open` 和撤臂状态 `retracted`。 |
| `look_at(target)` | 空爪时移动机械臂，将腕部相机对准可达台面。`target` 填台面 ID。 |
| `pick(target)` | 从可达台面侧抓单件物品。控制器对齐、夹紧、抬升并退出取物区，随后核对 `held_object`。 |
| `place_on(object, target)` | 直立放下手中物品，释放、检查台面支撑并自动撤臂。成功时返回 `placed_on` 和 `retracted`。 |
| `retract()` | 空爪时退回待机姿态。放置后已自动撤离就无需再调用。 |
| `release()` | 原位松爪。仅在物品已有支撑时使用，不可悬空释放。 |

[公共 Worker](../../robot_agent/worker.py) 会为每个子任务加上 `report_task_result(task_id, success, summary, failure_reason)`。用当前 `task_id` 单独上报一次并结束子任务。失败时说明具体原因，成功时省略 `failure_reason` 或传空字符串。

## 示例 · 从高架交接水瓶

在[场景 02](../../configs/scenes/high_shelf_transfer.yaml) 中，`franka_1` 负责第一段搬运。首帧已看清目标时，可以省略 `look_at`。

```text
look_at(target="high_shelf")
pick(target="water_bottle")
place_on(object="water_bottle", target="handoff_table")
```

**交接条件**　抓取后 `held_object` 应为 `water_bottle`。放置后确认 `placed_on="handoff_table"`、`held_object` 为空且 `retracted=true`。如果反馈已确认放稳和撤离，即可上报，由 Stretch 接手。此时重新伸臂观察会占用交接区。

[高架接力详解](../../docs/high-shelf-transfer.md) · [场景 03 客房补给](../../docs/scenes.md#hotel-turnover) · [场景 07 货盘装载](../../docs/scenes.md#warehouse-transport) · [场景 08 装箱供料](../../docs/scenes.md#collaborative-packing)

## 配置与实现

[硬件与相机](../../configs/robot_types/franka/robot.yaml) · [技能与参数](../../configs/robot_types/franka/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [Panda 逆运动学](robot/motion.py)
