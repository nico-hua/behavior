# TurtleBot VLM Agent · 门口巡检

TurtleBot 负责读取会议室门口的通行标识，并退回等待位让出入口。只有识别为绿牌且车辆已停回等待位，中心才会派 Stretch 送水。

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
| 巡检位置 | [场景 05](../../configs/scenes/inspection_delivery.yaml) 中，`turtlebot_1` 从世界坐标 (−1.00, 0.92) m 出发，驶到 (−0.25, 0.92) m 观察标牌，随后返回起点。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 读取最新前视画面，可用于检查标牌是否位于画面中央。正式判读需调用 `inspect_sign`。 |
| `get_robot_pose()` | 读取车身世界位置与航向，辅助检查停车偏差。 |
| `navigate(target)` | 只接受 `sign_station`。驶到标牌前并调整朝向，同时清空上次巡检结果。 |
| `rotate_base(angle_deg)` | 相对当前朝向原地旋转 −90° 至 90°，正值左转，负值右转。 |
| `inspect_sign()` | 在巡检位采集 3 帧 RGB，返回标识 `sign`、颜色 `reading`、采样步号 `sample_step` 和 `confidence`。 |
| `return_home()` | 返回场景配置的初始等待位并停车，检查 `parked`。无论读到哪种颜色，都要先让行。 |

[公共 Worker](../../robot_agent/worker.py) 会为每个子任务加上 `report_task_result(task_id, success, summary, failure_reason)`。用当前 `task_id` 单独上报一次并结束子任务。失败时说明具体原因，成功时省略 `failure_reason` 或传空字符串。

## 示例 · 判断能否配送

每次巡检都要重新采样。以下三步各调用一次，返回等待位后再上报结果。

```text
navigate(target="sign_station")
inspect_sign()
return_home()
```

[识别程序](vision.py) 只检查每帧中央四分之一宽、四分之一高的区域。某种颜色的有效像素占比至少为 65%，另一种颜色不足 4%，该帧才判为红或绿。三帧判定必须一致，否则结果为 `unknown`。`confidence` 取三帧颜色占比得分中的最低值。

| 读牌与停车结果 | 上报与后续动作 |
| --- | --- |
| `green` 且 `parked=true` | 上报成功，摘要中写明 `access_sign`、颜色和采样步号，中心可继续配送。 |
| `red` | 退回后上报失败，说明“红牌禁止配送”。 |
| `unknown` 或图像不可用 | 退回后上报失败，说明“无法确认，停止配送”。 |
| 未确认 `parked=true` | 即使是绿牌也不能放行，报告停车异常。 |

场景初始为绿牌。每次成功重置后，标牌按红、灰、绿循环，灰牌用于测试无法识别时的处理。

## 配置与实现

[硬件与相机](../../configs/robot_types/turtlebot/robot.yaml) · [技能与参数](../../configs/robot_types/turtlebot/skills.yaml) · [任务提示词](assigned.md) · [插件](plugin.py) · [仿真适配器](adapter.py) · [颜色识别](vision.py) · [场景验收](../../docs/scenes.md#inspection-delivery)
