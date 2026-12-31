# 多机器人协作场景设计（03–08）

现有的 [双 Stretch 分区协作](scenes.md#dual) 和 [Franka 与 Stretch 高架接力](high-shelf-transfer.md) 分别展示了并行工作与串行交接。下面六个方案进一步考察任务汇合、共享通道、感知决策、环境操作、移动交接和双臂运输。

**实施状态**　03–08 均已提供场景配置和机器人 Agent。本文保留最初的布局与技能设计，实际物体、工位、启动命令和验收方法以[仿真场景手册](scenes.md#catalog)及对应 YAML 为准。

| 场景 | 机器人组合 | 核心问题 | 相对难度 |
| --- | --- | --- | --- |
| [03 客房清理与补给](#hotel-turnover) | Franka + Stretch | 两项准备工作完成后才能送水 | 低 |
| [04 双机器人物品交换](#dual-buffer-swap) | Stretch × 2 | 怎样借用中转台并错开共享通道 | 中 |
| [05 智能巡检与配送](#inspection-delivery) | TurtleBot + Stretch | 如何让巡检结果决定是否配送 | 中 |
| [06 厨房取物与备餐](#kitchen-preparation) | Fetch + Stretch | 如何操作柜门并共用早餐桌 | 较高 |
| [07 智能仓储物流](#warehouse-transport) | Franka + Freight + Stretch | 如何在移动平台上装载、运输、卸货 | 较高 |
| [08 多机器人协同装箱](#collaborative-packing) | Franka + Stretch + R1 | 如何集齐订单并双臂搬运整箱 | 高 |

**阅读任务图**　箭头表示前置任务。一个搬运节点包含接近、观察、抓取、运输、放置和撤离。每台机器人一次只执行一个节点。03、04 提供[任务图](../central_planner/fleet.py)的 JSON 示例，05–08 用流程图说明预期行为。

<a id="hotel-turnover"></a>

## 03　客房清理与补给 · `hotel_turnover`

> 请清走客厅绿色桌上的易拉罐，送到回收台。再把高架上的新水瓶直立放在绿色桌中央。

**布局与分工**　沿用[高架交接场景](../configs/scenes/high_shelf_transfer.yaml)的支架、高架和蓝色交接桌。易拉罐占用绿色目标桌，左侧增设空回收台。回收台使用可放置的台面，便于直接复用现有的放置校验。

| 实例 | 可达台面 | 任务 |
| --- | --- | --- |
| `franka_1` | `high_shelf`、`handoff_table` | 从高架取瓶，直立放到交接桌中央并撤臂 |
| `stretch_1` | `destination_table`、`return_table`、`handoff_table` | 清走易拉罐，随后接瓶并送回绿色桌 |

[场景配置](../configs/scenes/hotel_turnover.yaml)中，绿色桌上的 `can` 初始坐标为 `[-0.85, -0.62, 0.588]`，`return_table` 中心为 `[-1.45, -0.62, 0.255]`，单位为米。回收台沿用绿色桌的工位接近参数。已在仿真中验证 Stretch 能持罐到达最左端并完成放置。

**调度要点**　取瓶和清桌可以同时开始。送水节点必须同时等待两项结果。即使水瓶已就位，只要易拉罐还在绿色桌上，Stretch 就不能开始接瓶。

```json
{
  "tasks": [
    {
      "id": "prepare", "robot_id": "franka_1", "depends_on": [],
      "description": "从 high_shelf 取下 water_bottle，直立放到 handoff_table 中央，松爪并撤臂。",
      "placement": {"object": "water_bottle", "target": "handoff_table"}
    },
    {
      "id": "clear", "robot_id": "stretch_1", "depends_on": [],
      "description": "将 destination_table 上的 can 搬到 return_table，松爪并收臂。",
      "placement": {"object": "can", "target": "return_table"}
    },
    {
      "id": "deliver", "robot_id": "stretch_1", "depends_on": ["prepare", "clear"],
      "description": "从 handoff_table 接取 water_bottle，直立送到 destination_table 中央并松爪。",
      "placement": {"object": "water_bottle", "target": "destination_table"}
    }
  ]
}
```

**验收**

- `deliver` 的开始时间不得早于 `prepare` 和 `clear` 中较晚的完成时间。检查 Franka 撤臂后 Stretch 才进入交接工位。
- 易拉罐在回收台，水瓶在绿色桌，交接桌为空，两件物品的 `held_by` 均为空。
- 沿用水瓶倾角上限 12° 和交接桌中心偏差上限 4.5 cm。绿色桌同样设置了 `placement_radius_m: 0.045`，使“中央”有可检查的数值标准。

**对照实验**　分别延长清桌和取瓶的耗时，检查送水是否始终等待较慢的分支。将交接落点移出允许范围，确认校验失败后不会继续接取。

<a id="dual-buffer-swap"></a>

## 04　双机器人物品交换 · `dual_buffer_swap`

> 请交换蓝桌上的易拉罐和棕桌上的水瓶，完成后两个中转台都要清空。

**布局与分工**　从[双 Stretch 场景](../configs/scenes/rs_int_dual.yaml)移除垃圾桶，增加两个共享台面。将两台机器人的操作范围分别限制在自己的终点桌和两个中转台，使单台机器人无法完成整个交换。

| 从左到右排列的工位 | 候选 X 坐标（米） | 初始物品 | 可操作实例 |
| --- | ---: | --- | --- |
| `blue_table` 蓝桌 | -1.12 | `can` | `robot_1` |
| `pad_left` 中转台 A | -0.45 | 空 | 两台 |
| `pad_right` 中转台 B | 0.45 | 空 | 两台 |
| `brown_table` 棕桌 | 1.12 | `water_bottle` | `robot_2` |

四个工位的候选 Y 坐标均为 -0.62 米。用 `workspace.reachable_surfaces` 声明上表的范围。两个中转台都需要 `surface`、`navigation_station` 和 `approach`，并为两端保留独立等待位。

**调度要点**　两台机器人先各自送到近端中转台并退回。第二阶段都要经过中央区域，先让左车取回水瓶并回到左侧，右车再取走易拉罐。最后一个节点依赖左车离开通道，这条依赖用于避免迎面相遇。

```json
{
  "tasks": [
    {
      "id": "stage_can", "robot_id": "robot_1", "depends_on": [],
      "description": "将 blue_table 的 can 放到 pad_left，收臂并退回蓝桌工位。",
      "placement": {"object": "can", "target": "pad_left"}
    },
    {
      "id": "stage_bottle", "robot_id": "robot_2", "depends_on": [],
      "description": "将 brown_table 的 water_bottle 放到 pad_right，收臂并退回棕桌工位。",
      "placement": {"object": "water_bottle", "target": "pad_right"}
    },
    {
      "id": "receive_bottle", "robot_id": "robot_1", "depends_on": ["stage_can", "stage_bottle"],
      "description": "从 pad_right 取 water_bottle，放到 blue_table，收臂并留在左侧等待位。",
      "placement": {"object": "water_bottle", "target": "blue_table"}
    },
    {
      "id": "receive_can", "robot_id": "robot_2", "depends_on": ["receive_bottle"],
      "description": "从 pad_left 取 can，放到 brown_table，收臂并留在右侧等待位。",
      "placement": {"object": "can", "target": "brown_table"}
    }
  ]
}
```

**验收**

- 蓝桌只留下水瓶，棕桌只留下易拉罐，两中转台为空，两件物品均已释放。
- 用底盘轨迹确认车辆退到等待位后才进入下一阶段。记录最小车距、近距制动次数及共享通道占用区间。
- `placement` 只能核实落物。要自动判定让行完成，还需检查底盘位置与通道边界。若第一阶段的接近轨迹重叠，先调整中转台间距或将两次送件改为串行。

**对照实验**　从任务图删去 `receive_bottle` 对 `stage_bottle` 的依赖，检查中心能否拒绝同一物品缺少交接顺序的计划。通道冲突另用轨迹检查，不能仅凭任务图无环就判定路径安全。

<a id="inspection-delivery"></a>

## 05　智能巡检与配送 · `inspection_delivery`

> 先看会议室门口的标识牌。绿色就送水，红色就停止配送并告诉我。看不清时也不要进入。

**布局与分工**　工作台 `supply_table` 上放水瓶，会议室门外设置巡检点 `sign_station` 和标识牌 `access_sign`，门内放置 `meeting_table`。TurtleBot 在门外读取标识并退到侧方等待位，Stretch 留在工作台附近，收到放行结果后才取水。

```mermaid
flowchart TD
    A["TurtleBot 到巡检点观察并让出门口"] --> B{"本次观察结果"}
    B -->|绿色| C["Stretch 取水并送到会议桌"]
    B -->|红色| D["停止配送并报告禁止进入"]
    B -->|遮挡或不确定| E["保持原位并报告无法确认"]
    C --> F["核对水瓶已放稳"]
```

**需要新增**

- 为 `turtlebot` 接入差速底盘和可用的 RGB 相机。提供 `navigate`、`rotate_base`、`observe`、`get_robot_pose`、`inspect_sign` 和 `return_home`。先验证站位、视角与停车精度。
- 每次重置时可随机切换标识。将颜色真值留给验收脚本，避免在规划上下文的物体名称和描述里直接给出答案。巡检上报应关联当次任务、标识 ID、观测帧和识别结果。
- 第一版只允许明确识别为绿色且门口已让出的检查节点上报成功。红色或无法识别时上报检查未通过，利用现有失败停派机制阻止配送。此时运行状态会显示失败，评测时应单独统计正确拒送。
- 后续扩展结构化条件分支，使“按用户要求拒送”也能正常结束。当前任务图没有 `condition` 字段，前置节点的文字摘要不能替代程序判断。

**验收**　分别测试绿牌、红牌和遮挡三种情况。绿牌时，水瓶最终在会议桌，取瓶晚于放行。其余两种情况下，水瓶仍在工作台，Stretch 没有抓取或进入会议室，并给出相应理由。另测标识在检查后改变的情况，评估是否需要进入前复检。

<a id="kitchen-preparation"></a>

## 06　厨房取物与备餐 · `kitchen_preparation`

> 从储物柜取出牛奶，把牛奶和工作台上的矿泉水一起放到早餐桌，最后关好柜门。

**布局与分工**　选取带可动柜门的资产 `kitchen_cabinet`，将 `milk_carton` 放在柜内，柜旁增设 `staging_table`。矿泉水放在另一侧工作台。早餐桌划分为两个互不重叠的目标区域。Fetch 操作柜门和牛奶，Stretch 配送矿泉水。

```mermaid
flowchart TD
    A["Fetch 开柜并把牛奶取到暂存台"] --> C["Fetch 将暂存台上的牛奶送至早餐桌"]
    B["Stretch 送水至早餐桌并退出操作区"] --> C
    C --> D["Fetch 返回储物柜并关门"]
    D --> E["核对两件物品和柜门状态"]
```

**调度要点**　柜前和取水区可以独立工作。暂存台让 Fetch 在早餐桌被占用期间可以松爪等待。Stretch 必须退出早餐桌操作区，Fetch 才能进入。保持柜门开启期间，任何底盘路径都应避开门扇扫过的区域。

**需要新增**

- 为 `fetch` 接入底盘、升降机构、头部相机、机械臂和夹爪。除导航和普通取放外，开发 `open_cabinet`、`pick_from_cabinet`、`close_cabinet`，并检查抓取把手、门扇关节限位和柜内净空。
- 按具体柜体关节定义可开启范围，记录开度与关门阈值。柜内取物后核实牛奶已脱离柜体。复位时恢复门角和物品。
- 首版可用两个独立承放面 `breakfast_milk` 和 `breakfast_water` 表示早餐桌的相邻区域，复用 `placement`。若改成一整张桌面，需要增加区域落点检查。

**验收**　牛奶和水瓶分别在指定位置，稳定且未被夹持。关门发生在两件物品送达之后，柜门回到标定的关闭范围。另测柜门卡住和早餐桌被占用，核对失败原因及已完成的物理动作。

<a id="warehouse-transport"></a>

## 07　智能仓储物流 · `warehouse_transport`

> 将高架上的商品运到出货区的绿色工作台，卸货后让运输机器人返回装货站。

**布局与分工**　左侧装货站 `dock_a` 位于 Franka 工作范围内，右侧卸货站 `dock_b` 与出货桌 `shipping_table` 位于 Stretch 工作范围内，中间留出运输通道。Freight 底盘加装有碰撞几何的载货平台 `freight_1_tray`。两端的机械臂只需在各自站点操作。

```mermaid
flowchart LR
    A["Freight 在 A 站对接停稳"] --> B["Franka 装货并撤臂"]
    B --> C["Freight 运至 B 站并停稳"]
    C --> D["Stretch 卸货至出货桌并退出"]
    D --> E["Freight 空载返回 A 站"]
```

**装卸放行条件**

| 下一步 | 必须先确认 |
| --- | --- |
| Franka 伸臂 | Freight 位于 A 站，对接位姿合格，底盘保持制动，平台为空 |
| Freight 离开 A 站 | 商品已释放且在平台上稳定，Franka 已撤臂 |
| Stretch 接货 | Freight 在 B 站对接停稳，商品仍在平台上 |
| Freight 返回 | 平台为空，商品已放稳在出货桌，Stretch 已退出装卸区 |

**需要新增**　为 `freight` 配置相机和承载平台，提供 `navigate`、`dock`、`undock`、`get_cargo_state`、`transport` 和 `return_home`。平台随底盘运动，需向场景同步其世界位姿和商品相对平台的位置。对接容差、制动状态与装卸区占用需要由程序检查。先完成空载对接，再验证静止装卸，最后测试带货起步、转弯和制动。

**验收**　检查商品全程受平台支撑的轨迹，统计相对滑移、倾角和两站对接误差。装卸时车辆不得移动，运输时商品不得掉落。最终商品位于出货桌，Freight 空载停在 A 站。故意制造对接偏差时，机械臂应保持等待。

<a id="collaborative-packing"></a>

## 08　多机器人协同装箱 · `collaborative_packing`

> 收集高架上的饮用水和工作台上的饼干盒、易拉罐，将它们装入蓝色周转箱，再把整箱搬到出货台。

**布局与分工**　备料台上设置独立的水瓶位、食品位和饮料位。Franka 从高架取瓶，Stretch 先后收集另外两件商品。R1 在打包工位旁待命。周转箱 `blue_tote` 两侧预留双臂抓取空间，出货台前预留持箱接近和撤离空间。

```mermaid
flowchart TD
    A["Franka 将水瓶送至水瓶位"] --> D["R1 装入水瓶"]
    B["Stretch 将饼干盒送至食品位"] --> C["Stretch 将易拉罐送至饮料位"]
    C --> D
    D --> E["R1 装入饼干盒"]
    E --> F["R1 装入易拉罐"]
    F --> G["R1 双臂搬运整箱至出货台"]
    G --> H["复核箱内清单和周转箱位置"]
```

**调度要点**　三个备料位置都应在 R1 可达范围内。进入打包区前确认两台供料机器人都已撤离。装箱顺序需结合箱内净空和夹爪进路验证。左右臂属于同一个 `r1_1` 实例，由同一控制器同步操作，整箱搬运是一个节点。

**需要新增**

- 接入 R1 的全向底盘、躯干、双臂和相机。提供 `move_base_xy`、可选左右臂的 `pick` 与 `place_in`，以及 `grasp_container_bimanual`、`lift_container`、`carry_container`、`place_container`。
- 为周转箱定义双侧抓取点、两臂相对位姿约束、箱体姿态和夹持丢失检测。先测空箱，再逐件增加载荷。
- 为每次装箱检查 `inside`，整箱搬运时持续跟踪内容物。现有放置验收匹配 `place_on`，新增 `place_container` 需要对应的物理验收逻辑。

**验收**　水瓶、饼干盒和易拉罐均在 `blue_tote` 内，箱体稳定放在 `shipping_table` 上，所有物体已释放。复核搬运过程中没有商品掉落。任一商品缺失时不得启动整箱搬运，单侧夹持丢失应中止搬运并报告状态。

## 实施顺序与复盘

| 阶段 | 先做什么 | 进入下一阶段前核对 |
| --- | --- | --- |
| 1 · 03、04 | 复用 Stretch 和 Franka，新增布局 | 物品交接、依赖汇合、车辆让行都能从轨迹复核 |
| 2 · 05、07 | 先接入 TurtleBot，再接入 Freight | 视觉判断有证据，对接不准时阻止装卸，运输全程可追踪 |
| 3 · 06 | 接入 Fetch，加入可动柜门和柜内取物 | 开闭状态可观测、可复位，同桌放置互不干扰 |
| 4 · 08 | 接入 R1，先空箱后满箱 | 双臂同步、箱体稳定、订单完整 |

### 接入新型号

当前项目[型号目录](../configs/robot_types/)已接入 Stretch、Franka、TurtleBot、Fetch、Freight 和 R1。启用新型号前需检查本体能否加载、相机挂点和控制器是否匹配。

1. 按[新型号接入教程](add-robot-vlm-agent.md)创建 `configs/robot_types/<type>/robot.yaml` 和 `skills.yaml`，声明实际硬件、相机、技能签名及限制。
2. 在 `robot_agents/<controller>_vlm_agent/plugin.py` 注册插件，提供提示词和仿真适配器。复用[公共机器人 Agent](robot-agent.md)的任务上下文、模型调用和上报流程。先测保持、停止、取消和复位，再开放移动与操作。
3. 在 `configs/scenes/<scene_id>.yaml` 定义物体、工位、实例和可达台面。为导航工位配置 `approach`。确保物体初始摆位与 `initial_relations` 一致。新增物理状态时同步扩展观测、验收和重置。

### 验证边界

- **静态检查**　按[场景手册](scenes.md#edit)运行 `behavior_runtime check` 检查布局和技能。底盘路径、碰撞、抓取净空和落点仍需在仿真中验证。
- **规划与执行**　先通过[中心 API](api.md#tasks)提交 `plan_only: true`，对照各节检查实例分配和关键依赖。实际执行时，[当前调度器](../central_planner/fleet_scheduler.py)在节点失败后停止派发，尝试取消并行任务，不会自动重规划。为便于复盘，记录已经改变的物理状态。
- **物理复核**　从 `records/runs/<run_id>/planning/dag.json` 读取计划，从 `result.json` 和任务事件核对节点时间、上报和 `placement_check`，从 `records/sessions/<session>/tasks/<task_id>/trajectory.jsonl` 核对运动。对比相同初始布局下的并行与串行总耗时，并分别记录物理成功率、错误放行次数和制动次数。

04–08 可用[协作验收脚本](../tests/verify_cooperation.py)复核任务。每轮恢复初始状态后再做下一次实验，以便比较结果。
