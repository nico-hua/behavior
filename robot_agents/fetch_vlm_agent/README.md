# Fetch VLM Agent · 开柜与备餐

Fetch 支持沿直线车道靠站、水平侧抓和操作滑门。场景通过 `workspace.bindings.cabinet` 与 `cabinet_surface` 指定柜体和柜内搁板。

<p align="center">
  <img src="../../docs/assets/robots/Fetch.png" width="300" alt="Fetch 机器人，蓝色相机头、白色升降躯干和带蓝色关节环的单臂，下方是深色轮式底盘">
  <br>
  <sub>图源：<a href="https://github.com/StanfordVL/BEHAVIOR-1K/blob/26f2c7ef7b9cf96bd0414f81e1e751e493762779/docs/assets/robots/Fetch.png">StanfordVL / BEHAVIOR-1K</a> · OmniGibson 模型</sub>
</p>

## 外观与硬件

Fetch 的蓝色相机头位于升降躯干顶部。白色机械臂从躯干侧面伸出，关节处带有蓝色饰环。圆形底盘负责靠站，手臂可在同一停车位置够到三个操作面。

| 部件 | 本项目中的仿真配置 |
| --- | --- |
| 底盘 | 双轮差速驱动，模型轮半径 61.3 mm、轮距 372 mm。当前控制器沿柜前标定路线直线对接。 |
| 躯干与机械臂 | 升降躯干的关节初值为 0.31 m，七轴单臂采用位置控制。抓取使用水平侧抓，柜内取物还需留出上方净空。 |
| 夹爪 | 平行双指夹爪，`sticky` 抓取模式。把手和物品共用同一夹爪，操作柜门前必须空手。 |
| 相机 | 可转动的头部 `head`（`eyes`）与腕部 `wrist`（`eef_link`），两路 RGB 均为 640 × 480。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 获取最新头部和腕部画面，检查把手位置或取物通道。 |
| `get_robot_pose()` | 读取底盘的世界位置与朝向。 |
| `navigate(target)` | 空爪对接可达台面，当前各台面共用一个底盘操作位。 |
| `get_cabinet_state()` | 读取 `door_travel_m`、`door_open`、`door_closed` 和 `held_object`。 |
| `open_cabinet()` | 抓住把手，沿导轨拉开滑门后松爪。行程达到 0.223 m 时 `door_open=true`。 |
| `pick_from_cabinet(target)` | 从已开启的柜内搁板侧抓并抬出一件可抓物，检查夹持宽度和柜内净空。 |
| `pick(target)` | 从可达的开放台面侧抓，柜门开度不影响此操作。 |
| `place_on(object, target)` | 将夹持物放到可达的空台面上，验证目标支撑。进入柜内还需检查开度和净空。 |
| `close_cabinet()` | 空爪时沿导轨关闭滑门。行程回到 0.012 m 以内时 `door_closed=true`。 |

## 控制与反馈

柜门动作只检查本机夹爪、对接与门体的物理状态。取放不绑定物品 ID、暂存站或其他机器人的进度。可抓物宽度上限为 87 mm。更换柜体、工作台或机器人朝向后需要重新确认手柄轨迹与侧向净空。

[公共 Worker](../../robot_agent/worker.py) 提供 `report_task_result`，任务上报字段在所有型号间共享。

## 配置与实现

[硬件与相机](../../configs/robot_types/fetch/robot.yaml) · [技能与参数](../../configs/robot_types/fetch/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [运动学与门状态](robot/motion.py) · [滑门柜模型](assets/cabinet.usda) · [场景验收](../../docs/scenes.md#kitchen-preparation)
