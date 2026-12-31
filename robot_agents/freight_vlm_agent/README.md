# Freight VLM Agent · 站间运输

Freight 通过 `workspace.bindings.stations` 读取可达车站，通过 `tray` 关联随底盘移动的货盘。沿标定车道可双向载货。

<p align="center">
  <img src="../../docs/assets/robots/Freight.png" width="300" alt="Freight 的低矮深灰色圆形底盘、浅色环形外壳和灰色顶面">
  <br>
  <sub>图源：<a href="https://github.com/StanfordVL/BEHAVIOR-1K/blob/26f2c7ef7b9cf96bd0414f81e1e751e493762779/docs/assets/robots/Freight.png">StanfordVL / BEHAVIOR-1K</a> · OmniGibson 模型，图中为安装货盘前的底盘</sub>
</p>

## 外观与硬件

Freight 车身低矮，深灰色底座上有浅色环形外壳。它没有机械臂和夹爪。[场景 07](../../configs/scenes/warehouse_transport.yaml) 在车身后上方安装了一块独立货盘，货物靠物理接触随车移动。

| 部件 | 本项目中的仿真配置 |
| --- | --- |
| 底盘 | 双轮差速驱动，模型轮半径 61.3 mm、轮距 372 mm。沿世界 X 轴往返，返程可以倒车，无需掉头。 |
| 货盘 | `freight_1_tray` 通过固定关节连接到底盘。场景中盘面为 0.36 × 0.34 m，厚 0.04 m。货物本身没有固定到车上。 |
| 相机 | 1 路前视 RGB，`front` 对应 `eyes`，分辨率 640 × 480。前向画面看不到后方货盘，判断载货状态要查询物理反馈。 |
| 行驶控制 | 线速度指令上限 0.155 m/s，加速度上限 0.28 m/s²。控制器持续检查货盘安装位置、货物支撑、偏心和倾角。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 读取最新前向图像，观察通道和工位。 |
| `get_robot_pose()` | 查询车身的世界坐标、姿态和航向。 |
| `get_cargo_state()` | 读取对接站、制动状态、载货标记、货物 ID 列表，以及盘心偏移与倾角。 |
| `dock(target)` | 空车驶到指定站并验证制动和停靠误差。 |
| `undock()` | 从已对接的站点空车驶向通道内侧，移动约 0.15 m 后停车。 |
| `navigate(target)` | 空车在直线车道内移动至指定站点。 |
| `transport(target)` | 盘上有一件稳定货物时，沿车道运抵指定站，检测货物支撑、偏移和倾角。 |
| `return_home()` | 空车回到场景给定的初始位置并停稳。 |

## 控制与反馈

对接使用 25 mm 位置容差和 0.045 rad 航向容差。离站时检查其他移动底盘和机械臂末端是否侵入作业空间。盘面偏移门限由 `placement_radius_m` 指定，货物倾角上限来自 `max_tilt_deg`，缺省为 12°。

[公共 Worker](../../robot_agent/worker.py) 提供 `report_task_result`，任务上报字段在所有型号间共享。

## 配置与实现

[硬件与相机](../../configs/robot_types/freight/robot.yaml) · [技能与参数](../../configs/robot_types/freight/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [行驶与货物检查](robot/drive.py) · [场景验收](../../docs/scenes.md#warehouse-transport)
