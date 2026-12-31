# TurtleBot VLM Agent · 门口巡检

TurtleBot 支持巡检车道内移动、相对旋转和 RGB 标识分类。车道工位与标识分别由 `workspace.bindings.inspection_station` 和 `sign` 指定。

<p align="center">
  <img src="../../docs/assets/robots/Turtlebot.png" width="300" alt="黑色 TurtleBot，低矮圆形底盘、多层托板和立柱，前向相机位于上层托板下方">
  <br>
  <sub>图源：<a href="https://github.com/StanfordVL/BEHAVIOR-1K/blob/26f2c7ef7b9cf96bd0414f81e1e751e493762779/docs/assets/robots/Turtlebot.png">StanfordVL / BEHAVIOR-1K</a> · OmniGibson 模型</sub>
</p>

## 外观与硬件

TurtleBot 有黑色圆形底盘，多根立柱支撑上方的层板，前向相机位于层板之间。车上没有机械臂或夹爪，当前型号只执行巡检和让行。

| 部件 | 本项目中的仿真配置 |
| --- | --- |
| 底盘 | 双轮差速驱动，模型轮半径 38 mm、轮距 230 mm。可前进、倒车和原地转向。 |
| 相机 | 1 路前视 RGB，`front` 对应 `eyes`，分辨率 640 × 480。相机随车身转向。 |
| 巡检位置 | [场景 05](../../configs/scenes/inspection_delivery.yaml) 中，`turtlebot_1` 从世界坐标 (−1.00, 0.92) m 出发，驶到 (−0.25, 0.92) m 观察标牌。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 读取当前前向 RGB 图像。 |
| `get_robot_pose()` | 读取车身世界位置与航向，辅助检查停车偏差。 |
| `navigate(target)` | 驶至绑定的巡检点，按工位朝向停车。 |
| `rotate_base(angle_deg)` | 相对当前朝向原地旋转 −90° 至 90°，正值左转，负值右转。 |
| `inspect_sign()` | 在巡检位采集 3 帧 RGB，返回标识 `sign`、颜色 `reading`、采样步号 `sample_step` 和 `confidence`。 |
| `return_home()` | 沿巡检通道回到起始位置，反馈 `parked`。 |

## 控制与反馈

[识别程序](vision.py) 在每帧中央取样，三帧判定一致时返回相应颜色，否则为 `unknown`。检测结果与是否回到初始位置分别记录。标识外观由启动时的 `--variant` 决定，重置恢复同一变体。读到某种颜色对当前任务的含义由用户指令决定。

[公共 Worker](../../robot_agent/worker.py) 提供 `report_task_result`，任务上报字段在所有型号间共享。

## 配置与实现

[硬件与相机](../../configs/robot_types/turtlebot/robot.yaml) · [技能与参数](../../configs/robot_types/turtlebot/skills.yaml) · [任务提示词](assigned.md) · [插件](plugin.py) · [仿真适配器](adapter.py) · [颜色识别](vision.py) · [场景验收](../../docs/scenes.md#inspection-delivery)
