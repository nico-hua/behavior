# Freight VLM Agent · 站间运输

Freight 在仓储通道内运送货物。Franka 在 A 站装货，Freight 把货物运到 B 站，Stretch 卸货并退出后，Freight 空车返回。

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
| `get_cargo_state()` | 查询站点 `dock`、制动 `braked`、载货标记 `loaded`、货物列表 `cargo`、对接误差 `dock_error_m`、货物偏心 `offset_m` 和倾角 `tilt_deg`。 |
| `dock(target)` | 空车对接指定站点并核验停车精度。即使出生位置就在 A 站，也要调用它完成初始确认。 |
| `undock()` | 从已对接的站点空车驶向通道内侧，移动约 0.15 m 后停车。 |
| `navigate(target)` | 空载沿标定通道前往 `dock_a` 或 `dock_b`，到站后检查对接结果。 |
| `transport(target)` | 在 A 站停稳且盘上恰有一件货物时驶向 `dock_b`。动作包含离站、载货行驶、到站制动与对接。 |
| `return_home()` | 卸货完成且卸货区已让空时，空载返回 `dock_a` 并停稳。离开 B 站前会检查其他机器人是否已退出站点周围 0.80 m 的范围。 |

[公共 Worker](../../robot_agent/worker.py) 会为每个子任务加上 `report_task_result(task_id, success, summary, failure_reason)`。用当前 `task_id` 单独上报一次并结束子任务。失败时说明具体原因，成功时省略 `failure_reason` 或传空字符串。

## 示例 · 场景 07 的三次派发

| 派发时机 | 本次调用 | 上报前核对 |
| --- | --- | --- |
| 初始空车到位 | `dock(target="dock_a")` | `dock="dock_a"`、`braked=true`、`loaded=false`，允许 Franka 装货。 |
| Franka 放稳水瓶并撤臂 | `get_cargo_state()`，确认只有 `water_bottle` 后调用 `transport(target="dock_b")` | `dock="dock_b"`、`braked=true`、`loaded=true`，允许 Stretch 卸货。 |
| Stretch 取走水瓶并撤离 | `get_cargo_state()`，确认货盘为空后调用 `return_home()` | `dock="dock_a"`、`braked=true`、`loaded=false`。 |

**验收细节**　仅停车还不能证明对接成功。控制器检查制动状态、站点距离不超过 25 mm、航向误差不超过 0.045 rad。场景 07 要求水瓶相对盘心的水平偏移不超过 45 mm，倾角不超过 12°。运输途中若失去支撑或超限，应停止并报告原因。

## 配置与实现

[硬件与相机](../../configs/robot_types/freight/robot.yaml) · [技能与参数](../../configs/robot_types/freight/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [行驶与货物检查](robot/drive.py) · [场景验收](../../docs/scenes.md#warehouse-transport)
