# Franka Panda VLM Agent · 固定臂交接

Franka Panda 是固定安装的七轴单臂，可侧抓物品并在可达台面之间移动。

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
| `place_on(object, target)` | 放下并释放物体，夹爪局部后退 0.16 m，确认目标台面提供支撑。成功时返回 `placed_on` 和实测 `retracted`。 |
| `retract()` | 空爪时将机械臂移回初始待机姿态。 |
| `release()` | 原位松爪。仅在物品已有支撑时使用，不可悬空释放。 |

## 控制与反馈

物体放稳和机械臂回到待机位是两个独立的物理状态。夹爪从物体旁退开时仍可能占据共享空间。可通过 `get_gripper_state` 读取 `retracted`。若机械臂与邻近设备的工作空间重叠，要检查实际净空。详见[高架取瓶](../../docs/scenes.md#handoff)。

[公共 Worker](../../robot_agent/worker.py) 提供 `report_task_result`，任务上报字段在所有型号间共享。

## 配置与实现

[硬件与相机](../../configs/robot_types/franka/robot.yaml) · [技能与参数](../../configs/robot_types/franka/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [Panda 逆运动学](robot/motion.py)
