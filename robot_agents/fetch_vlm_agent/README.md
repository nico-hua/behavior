# Fetch VLM Agent · 开柜与备餐

Fetch 在柜前拉开滑门取出牛奶，经暂存台将牛奶送到早餐桌，等两件饮品都就位后关门。Stretch 负责送水。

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
| 躯干与机械臂 | 升降躯干的关节初值为 0.31 m，七轴单臂采用位置控制。取奶使用水平侧抓，柜内取物还需留出上方净空。 |
| 夹爪 | 平行双指夹爪，`sticky` 抓取模式。把手和牛奶共用同一夹爪，操作柜门前必须空手。 |
| 相机 | 可转动的头部 `head`（`eyes`）与腕部 `wrist`（`eef_link`），两路 RGB 均为 640 × 480。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 获取最新头部和腕部画面，检查把手位置或取物通道。 |
| `get_robot_pose()` | 读取底盘的世界位置与朝向。 |
| `navigate(target)` | 空爪时对接 `cabinet_shelf`、`staging_table` 或 `breakfast_milk`。三个位置共用同一停车点，抓到牛奶后直接放置。 |
| `get_cabinet_state()` | 查询门行程 `door_travel_m`、开闭状态、`held_object` 以及两份饮品的就位状态 `milk_ready`、`water_ready`。 |
| `open_cabinet()` | 抓住把手，沿导轨拉开滑门后松爪。行程达到 0.223 m 时 `door_open=true`。 |
| `pick_from_cabinet(target)` | 从已打开的柜内搁板侧抓 `milk_carton`，抬升并退出柜体。 |
| `pick(target)` | 从暂存台抓取 `milk_carton`。此时柜门仍须保持打开，不能用此工具直接从柜内取奶。 |
| `place_on(object, target)` | 将手中的牛奶直立放在 `staging_table` 或 `breakfast_milk`，检查支撑并撤臂。放到早餐桌前须确认水已就位。 |
| `close_cabinet()` | 两份饮品都就位且夹爪空闲时关门。行程回到 0.012 m 以内时 `door_closed=true`。 |

[公共 Worker](../../robot_agent/worker.py) 会为每个子任务加上 `report_task_result(task_id, success, summary, failure_reason)`。用当前 `task_id` 单独上报一次并结束子任务。失败时说明具体原因，成功时省略 `failure_reason` 或传空字符串。

## 示例 · 场景 06 的三个 Fetch 子任务

[厨房场景](../../configs/scenes/kitchen_preparation.yaml) 将 Fetch 的动作分成三个独立节点。每次只执行当前节点，确认结果后上报，等待中心派发下一步。

1. **开柜并暂存**。空爪靠站后打开柜门，确认 `door_open=true` 再取奶。放置成功后检查 `placed_on="staging_table"`，保持柜门打开。此时 Stretch 可以并行送水。

```text
navigate(target="cabinet_shelf")
open_cabinet()
pick_from_cabinet(target="milk_carton")
place_on(object="milk_carton", target="staging_table")
```

2. **送奶**。等水放稳且 Stretch 退回工作台后，重新抓取暂存的牛奶，放到早餐桌的牛奶区。

```text
pick(target="milk_carton")
place_on(object="milk_carton", target="breakfast_milk")
```

3. **关门**。用 `get_cabinet_state()` 确认 `milk_ready` 和 `water_ready` 均为真，且 `held_object` 为空，再调用 `close_cabinet()`。最终核实门已关好、夹爪已松开。

## 配置与实现

[硬件与相机](../../configs/robot_types/fetch/robot.yaml) · [技能与参数](../../configs/robot_types/fetch/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [运动学与门状态](robot/motion.py) · [滑门柜模型](assets/cabinet.usda) · [场景验收](../../docs/scenes.md#kitchen-preparation)
