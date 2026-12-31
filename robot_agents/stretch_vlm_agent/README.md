# Stretch VLM Agent · 移动取放

Stretch 负责在不同工位之间搬运单件物品。它可以从 Franka 撤离后的交接桌取走水瓶，也可以把易拉罐投入垃圾桶。到站后，头部相机帮助判断台面方向，腕部相机用于确认夹爪是否对准目标。

<p align="center">
  <img src="../../docs/assets/robots/Stretch.png" width="300" alt="白色低底盘上的竖直立柱，顶部为相机，侧面伸出水平机械臂和双指夹爪">
  <br>
  <sub>图源：<a href="https://github.com/StanfordVL/BEHAVIOR-1K/blob/26f2c7ef7b9cf96bd0414f81e1e751e493762779/docs/assets/robots/Stretch.png">StanfordVL / BEHAVIOR-1K</a> · OmniGibson 模型</sub>
</p>

## 外观与硬件

白色底盘一侧竖起细长立柱，顶部是带黑色镜头的相机头。机械臂沿立柱升降，再从车身侧面水平伸出。取物时需要先把车身停到合适的侧向距离。

| 部件 | 本项目中的仿真配置 |
| --- | --- |
| 底盘 | 双轮差速驱动，可前进、倒车和原地旋转，不能横移。模型的驱动轮半径为 50 mm。 |
| 手臂与夹爪 | 1 个升降关节、4 段伸缩关节和腕部偏航、俯仰、滚转关节。双指夹爪采用开合控制和 `sticky` 抓取模式，一次搬一件。 |
| 相机 | 头部 `head`（`eyes`）可水平和俯仰转动，腕部 `wrist`（`eef_link`）随机械臂运动。两路 RGB 均为 640 × 480。 |

常规导航以夹爪开合指令选择巡航上限，张开时为 0.30 m/s，闭合时为 0.22 m/s。控制器限制加减速，沿直线行驶时会忽略地图栅格带来的细小偏移。避碰和取消任务仍可立即制动。

## Agent 工具

型号定义了 11 个工具。[运行时](../../robot_agent/skills.py) 按场景物体和实例工作区生成参数列表。例如场景 04 没有容器，Agent 就看不到 `place_in`。

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 保持姿态，读取新一组头部和腕部画面。适合补帧或等待物体静止。 |
| `get_robot_pose()` | 读取底盘世界坐标（米）、姿态四元数和航向 `yaw_rad`（弧度）。 |
| `look_at_gripper()` | 把头部相机转到夹爪工作区，水平角 −90°、俯仰角 −65°。 |
| `look(pan_deg, tilt_deg)` | 设定头部绝对角度。至少传一个轴，另一轴保持原目标。水平约 −223.45° 至 85.94°，俯仰约 −87.66° 至 45.26°。转头不会移动腕部相机。 |
| `navigate(target)` | 前往已配置接近位姿的工位，按地图行驶并对齐工位朝向。`target` 填工位 ID，例如 `brown_table`。 |
| `move_base(distance_m)` | 沿车身方向微调，正值前进、负值后退，位移绝对值为 0.10–0.20 m。 |
| `rotate_base(angle_deg)` | 原地微调航向，正值左转、负值右转，角度绝对值为 5–30°。 |
| `pick(target)` | 空爪时侧抓可达台面上的物品，抬升并收臂。抓前用最新腕部图像确认物品居中且进路通畅。 |
| `place_on(object, target)` | 把手中物品放到有可达空位的台面上，松爪并撤回。 |
| `place_in(object, target)` | 对准目标容器开口，释放物品并撤回。当前技能不支持从容器中取物。 |
| `release()` | 在当前位置张开夹爪。任务指定落点时使用相应的放置工具。 |

[公共 Worker](../../robot_agent/worker.py) 会为每个子任务加上 `report_task_result(task_id, success, summary, failure_reason)`。用当前 `task_id` 单独上报一次并结束子任务。失败时说明具体原因，成功时省略 `failure_reason` 或传空字符串。

## 示例 · 把棕桌上的水瓶放入垃圾桶

在[场景 01](../../configs/scenes/rs_int_dual.yaml) 中，`robot_2` 可按下列顺序操作。每行代表一次独立调用，抓取前需确认腕部画面，抓稳后才能驶离。

```text
navigate(target="brown_table")
look_at_gripper()
pick(target="water_bottle")
navigate(target="trash_bin")
place_in(object="water_bottle", target="trash_bin")
```

**完成条件**　放置动作返回 `controller_result` 仅表示控制器完成了动作。结合新画面核对落点，仿真验收时还要检查水瓶的 `inside` 包含 `trash_bin` 且 `held_by` 为空。如果子任务另有 `completion.finish_at`，须先按要求回到等待工位并停车。

[单机与双机示例](../../docs/scenes.md#single) · [场景 04 双车交换](../../docs/scenes.md#dual-buffer-swap) · [场景 07 货盘卸货](../../docs/scenes.md#warehouse-transport)

## 配置与实现

[硬件与相机](../../configs/robot_types/stretch/robot.yaml) · [技能与参数](../../configs/robot_types/stretch/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [抓取高度与落点](robot/props.py)
