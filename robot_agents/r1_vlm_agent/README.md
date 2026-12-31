# Galaxea R1 VLM Agent · 双臂装箱与搬箱

R1 双臂属于同一机器人实例，支持单臂俯抓与双臂同步搬箱。`workspace.bindings.container` 绑定标定箱体。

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
| `get_gripper_state()` | 查询左右爪夹持物 `left`、`right` 和同步夹持状态 `holding_both`。 |
| `move_base_xy(dx, dy)` | 双爪空闲时按世界坐标微调。`dx` 为 −0.20 至 0.20 m，`dy` 为 −0.10 至 0.10 m，目标须留在通道内。 |
| `pick(target)` | 根据实际支撑面、抓取朝向和底盘可达范围选择工作臂并俯抓。 |
| `place_in(object, target)` | 按实测箱内占用选择有足够夹爪净空的位置，释放后核验包含关系和速度。 |
| `grasp_container_bimanual(target)` | 两爪空闲时抓住可达台面上箱体的两侧，记录此时实际载荷。 |
| `lift_container()` | 双侧夹牢后同步抬箱，检查箱体已离开台面。 |
| `carry_container(target)` | 将已抬起的箱子平移至指定可达台面上方。 |
| `place_container(object, target)` | 降低箱体、松开双爪，验证下方台面的支撑及原载荷是否仍在箱内。 |

## 控制与反馈

控制器不读取订单。空箱和部分装载均可搬运，物品来源由实时支撑关系决定。标定箱体沿 X 轴有三个夹爪落点，取决于箱壁尺寸和开爪净空。搬箱时持续检查双侧夹持、腕距、8° 倾角上限和实际载荷。`packed` 与 `stage` 留在执行轨迹中，Agent 无法通过夹爪查询获取整箱清单或流程阶段。

[公共 Worker](../../robot_agent/worker.py) 提供 `report_task_result`，任务上报字段在所有型号间共享。

## 配置与实现

[硬件与相机](../../configs/robot_types/r1/robot.yaml) · [技能与参数](../../configs/robot_types/r1/skills.yaml) · [任务提示词](agent/prompts/assigned.md) · [插件](plugin.py) · [仿真适配器](robot/adapter.py) · [逆运动学与箱内判定](robot/motion.py) · [周转箱模型](assets/blue_tote.usda) · [场景验收](../../docs/scenes.md#collaborative-packing)
