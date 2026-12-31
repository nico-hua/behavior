# Galaxea R1 VLM Agent · 双臂装箱与搬箱

R1 用单臂逐件装箱，再用双臂搬运整箱。中心给同一个机器人实例派发任务，两条手臂共用一套控制器和任务状态。

<p align="center">
  <img src="../../docs/assets/robots/R1.png" width="300" alt="Galaxea R1，白色横向双臂、两只平行夹爪、可弯折的躯干和带轮底座">
  <br>
  <sub>图源：<a href="https://github.com/StanfordVL/BEHAVIOR-1K/blob/26f2c7ef7b9cf96bd0414f81e1e751e493762779/docs/assets/robots/R1.png">StanfordVL / BEHAVIOR-1K</a> · OmniGibson 模型</sub>
</p>

## 外观与硬件

白色机身顶部是横向相机头，两条机械臂分列躯干两侧。躯干通过多段连杆与带轮底座相连。装箱时单臂向下抓取，搬箱时两只夹爪从箱体两侧同步夹紧。

| 部件 | 本项目中的仿真配置 |
| --- | --- |
| 底盘 | 全向底盘。虽然配置写有 `fixed_base: true`，模型仍通过虚拟 X、Y 平移关节和偏航关节运动。当前路线限于打包通道。 |
| 躯干与双臂 | 4 个躯干关节，两条各有 6 个旋转关节的机械臂，各配一只平行双指夹爪，使用 `sticky` 抓取模式。 |
| 相机 | 头部 `head`（`eyes`）、左腕 `left_wrist`（`left_eef_link`）、右腕 `right_wrist`（`right_eef_link`），三路 RGB 均为 640 × 480。 |

## Agent 工具

| 工具 | 用法与限制 |
| --- | --- |
| `observe()` | 获取头部和两腕的新画面，观察备料位置、箱口及两侧夹爪。 |
| `get_robot_pose()` | 读取底盘在世界坐标系中的位置与朝向。 |
| `get_gripper_state()` | 查询左右爪夹持物 `left`、`right`，箱内物品 `packed`，搬箱阶段 `stage` 和双侧夹持标记 `holding_both`。 |
| `move_base_xy(dx, dy)` | 双爪空闲时按世界坐标微调。`dx` 为 −0.20 至 0.20 m，`dy` 为 −0.10 至 0.10 m，目标须留在通道内。 |
| `pick(target)` | 根据商品选择备料位和工作手臂，自动横移、俯抓并抬起。抓饼干盒时按盒子朝向转腕。 |
| `place_in(object, target)` | 用当前持物臂把单件商品放入 `blue_tote` 的对应槽位，松爪退出并检查商品是否放稳。 |
| `grasp_container_bimanual(target)` | 确认订单齐全、双爪空闲且箱子仍在打包台上，同步夹住 `blue_tote` 的两侧。 |
| `lift_container()` | 双侧夹牢后同步抬箱，检查箱体已离开台面。 |
| `carry_container(target)` | 将已抬起的箱子低速移至 `shipping_table` 上方，持续检查夹持、箱体姿态和箱内货物。 |
| `place_container(object, target)` | 将整箱降到出货台，双爪松开并撤离，确认箱体有支撑且商品齐全。 |

[公共 Worker](../../robot_agent/worker.py) 会为每个子任务加上 `report_task_result(task_id, success, summary, failure_reason)`。用当前 `task_id` 单独上报一次并结束子任务。失败时说明具体原因，成功时省略 `failure_reason` 或传空字符串。

## 示例 · 场景 08 的装箱顺序

[协同装箱场景](../../configs/scenes/collaborative_packing.yaml) 中，Franka 和 Stretch 先备料并让出工位。`r1_1` 每个装箱节点只处理一件商品，先调用 `pick(target)`，再调用 `place_in(object, target="blue_tote")`。控制器自动对位，无需手动导航。

| 顺序 | 商品 | 备料台 | 工作臂 | 放置位置 |
| --- | --- | --- | --- | --- |
| 1 | 水瓶 `water_bottle` | `water_pad` | 左臂 | 箱内 X = −0.143 m |
| 2 | 饼干盒 `cookie_box` | `food_pad` | 右臂 | 箱内 X = 0 |
| 3 | 易拉罐 `can` | `drink_pad` | 左臂 | 箱内 X = +0.143 m |

每次放置后，`packed` 应包含截至当前的全部商品，`left` 和 `right` 均应为空。三件齐全后，在同一个搬箱节点中依次调用以下工具。

```text
get_gripper_state()
grasp_container_bimanual(target="blue_tote")
lift_container()
carry_container(target="shipping_table")
place_container(object="blue_tote", target="shipping_table")
```

**搬箱验收**　夹箱、抬箱、移箱后依次检查 `stage` 为 `grasped`、`lifted`、`at_destination`，且 `holding_both=true`。单侧失握、掉货或箱体倾角超过 8° 会触发保护。落台后确认 `placed_on="shipping_table"`、左右爪均为空、`packed` 仍含三件商品。

## 配置与实现

[硬件与相机](../../configs/robot_types/r1/robot.yaml) · [技能与参数](../../configs/robot_types/r1/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [逆运动学与箱内判定](robot/motion.py) · [周转箱模型](assets/blue_tote.usda) · [场景验收](../../docs/scenes.md#collaborative-packing)
