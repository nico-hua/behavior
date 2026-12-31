# 仿真场景手册

[九个场景](../configs/scenes/) 共用 OmniGibson `Rs_int` 的地板，物体和机器人由 YAML 定义。物体数不含地板和机器人。

| 场景 ID                                           | 机器人                     | 物体数 | 适合验证                     | 配置文件                                                                      |
| ------------------------------------------------- | -------------------------- | -----: | ---------------------------- | ----------------------------------------------------------------------------- |
| [rs_int](#single)（默认）                          | Stretch                    |      5 | 单机导航、桌面抓取、投放入桶 | [rs_int.yaml](../configs/scenes/rs_int.yaml)                                   |
| 01 [rs_int_dual](#dual)                            | Stretch × 2               |      5 | 并行观察、分区操作、汇总结果 | [rs_int_dual.yaml](../configs/scenes/rs_int_dual.yaml)                         |
| 02 [high_shelf_transfer](#handoff)                 | Franka Panda + Stretch     |      6 | 高架取瓶、交接送达           | [high_shelf_transfer.yaml](../configs/scenes/high_shelf_transfer.yaml)         |
| 03 [hotel_turnover](#hotel-turnover)               | Franka Panda + Stretch     |      8 | 并行清桌与备水，完成后送水   | [hotel_turnover.yaml](../configs/scenes/hotel_turnover.yaml)                   |
| 04 [dual_buffer_swap](#dual-buffer-swap)           | Stretch × 2               |      6 | 双机器人物品交换             | [`dual_buffer_swap.yaml`](../configs/scenes/dual_buffer_swap.yaml)           |
| 05 [inspection_delivery](#inspection-delivery)     | TurtleBot + Stretch        |      5 | 智能巡检与配送               | [`inspection_delivery.yaml`](../configs/scenes/inspection_delivery.yaml)     |
| 06 [kitchen_preparation](#kitchen-preparation)     | Fetch + Stretch            |      8 | 厨房取物与备餐               | [`kitchen_preparation.yaml`](../configs/scenes/kitchen_preparation.yaml)     |
| 07 [warehouse_transport](#warehouse-transport)     | Franka + Freight + Stretch |      8 | 智能仓储物流                 | [`warehouse_transport.yaml`](../configs/scenes/warehouse_transport.yaml)     |
| 08 [collaborative_packing](#collaborative-packing) | Franka + Stretch + R1      |     14 | 多机器人协同装箱             | [`collaborative_packing.yaml`](../configs/scenes/collaborative_packing.yaml) |

[启动与停止](#launch) · [场景配置与测试指令](#catalog) · [用 HTTP 提交和检查任务](#live) · [修改场景](#edit) · [任务控制台](web-console.md)

<a id="launch"></a>

## 1. 启动、停止和切换场景

首次部署先在根目录 `.env` 填写[模型配置](../README.md#模型配置)和[公共启动参数](../README.md#公共启动参数)。在 Linux 服务器的同一 Bash 终端执行下列命令，`API` 端口应与 `BEHAVIOR_PORT` 一致。

```bash
cd /home/yousatech/behavior
conda activate behavior
API=http://127.0.0.1:18080
bash behavior.sh status
```

看到 `Not running` 后，执行[所选场景](#catalog)的启动命令。服务会一并启动机器人和[任务控制台](http://10.192.48.203:18080/)。临时切换显卡可在 `start` 命令末尾加 `--gpu 0`。

**服务无登录鉴权。** 当前监听 `0.0.0.0:18080`，仅限可信网络。只需本机访问时加 `--host 127.0.0.1`，打开[本机控制台](http://127.0.0.1:18080/)。

<a id="ready"></a>

### 确认就绪

在控制台或通过 `/health` 确认 `scene_id` 正确、`ready=true` 且 `busy=false` 后再提交任务。

```bash
curl -fsS "$API/health" | jq '{scene_id,session,ready,busy,active_task_id,simulation_ready,planner_configured,agent_configured}'
```

- 首次加载 Isaac Sim 需要时间。长时间未就绪时查看 `runtime/behavior.log` 和 `records/sessions/<session>/console.log`。
- WebRTC 客户端连接 `10.192.48.203`，默认信令端口 TCP `49100`、媒体端口 UDP `47998`。用 `curl -fsS "$API/stream" | jq .` 查看实际配置。

### 停止或切换

停止会取消运行中的任务。等任务结束后执行以下命令，重复检查 `status`，直到显示 `Not running` 再启动新场景。

```bash
bash behavior.sh stop
bash behavior.sh status
```

恢复初始布局只需[重置场景](api.md#reset)。切换场景、修改 YAML 或 `.env` 后需要重启。

<a id="catalog"></a>

## 2. 场景配置与测试指令

[启动](#launch)并[确认就绪](#ready)后，将一条指令粘贴到控制台「新任务」，或[通过 HTTP 提交](#live)。「仅规划」检查任务图，「规划并执行」驱动机器人。重测前核对物品位置，必要时[重置场景](api.md#reset)。

场景 YAML 定义初始物体、可达范围、设备绑定和仿真参数。规划器根据本次指令、场景事实和机器人技能生成任务图。下面的示例只供手动测试，节点数量、依赖和分工由模型决定。

表中为 YAML 初始世界坐标 `[x, y, z]`，单位为米。实时位置见 `GET /scene`。

<a id="single"></a>

### rs_int · 单台 Stretch

[场景配置 rs_int.yaml](../configs/scenes/rs_int.yaml)。省略 `--scene` 时也会加载这个场景。

```bash
bash behavior.sh start --scene configs/scenes/rs_int.yaml
```

`robot_1` 从 `[-0.85, 0, 0.02]` 出发，配有头部和腕部相机，可在两张桌子间搬运物品或投放入桶，暂不支持从桶中取物。

| 物体 ID          | 名称和用途                   | 初始位置                  |
| ---------------- | ---------------------------- | ------------------------- |
| `blue_table`   | 蓝桌，固定台面和导航工位     | `[-0.09, -0.62, 0.25]`  |
| `can`          | 易拉罐，初始在蓝桌上，可抓取 | `[-0.09, -0.62, 0.578]` |
| `brown_table`  | 棕桌，固定台面和导航工位     | `[0.42, -0.62, 0.255]`  |
| `water_bottle` | 水瓶，初始在棕桌上，可抓取   | `[0.55, -0.62, 0.595]`  |
| `trash_bin`    | 垃圾桶，固定容器和导航工位   | `[0.92, -0.62, 0.2]`    |

> 请把蓝桌上的易拉罐放进垃圾桶。

<a id="dual"></a>

### 01　双 Stretch 分区协作 · `rs_int_dual`

**配置与启动**　[configs/scenes/rs_int_dual.yaml](../configs/scenes/rs_int_dual.yaml)

```bash
python -B -m behavior_runtime check --scene configs/scenes/rs_int_dual.yaml &&
  bash behavior.sh start --scene configs/scenes/rs_int_dual.yaml
```

#### 机器人设置

| 实例 ID     | 型号    | 初始位置             | 初始方位                 |
| ----------- | ------- | -------------------- | -------------------------------- |
| `robot_1` | Stretch | `[-0.85, 0, 0.02]` | 通道左侧         |
| `robot_2` | Stretch | `[1.39, 0, 0.02]`  | 通道右侧 |

两台 Stretch 的初始朝向均为 `[0, 0, 0, 1]`（xyzw），各有头部相机 `head` 和腕部相机 `wrist`。两台机器人的工作区均未额外限制工位。

#### 物品与工位

| 物体 ID          | 名称和用途                                 | 初始位置                  |
| ---------------- | ------------------------------------------ | ------------------------- |
| `blue_table`   | 蓝桌，左侧取物台面和导航工位               | `[-0.45, -0.62, 0.25]`  |
| `can`          | 易拉罐，初始在蓝桌上，可抓取               | `[-0.45, -0.62, 0.578]` |
| `brown_table`  | 棕桌，右侧取物台面和导航工位               | `[0.42, -0.62, 0.255]`  |
| `water_bottle` | 水瓶，初始在棕桌上，可抓取                 | `[0.42, -0.62, 0.595]`  |
| `trash_bin`    | 垃圾桶，两台机器人共用的固定容器和导航工位 | `[0.92, -0.62, 0.2]`    |

三个工位的接近偏移均为 `[0, 0.62]`，朝向为 `0°`。两台机器人经过同一通道或共用垃圾桶时应错开。

#### 测试指令

> 请让 robot_1、robot_2 并行观察各自的夹爪，最后由 robot_1 汇总所有结果。

两条观察任务应能并行。`robot_1` 应等两台机器人都完成观察后再汇总两份结果。

| 用户指令                                                                              | 执行后检查                                                          |
| ------------------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| 请让 robot_1 观察蓝桌上的物品，robot_2 观察棕桌上的物品，各自汇报物品名称，不要抓取。 | 两份报告分别识别出易拉罐和水瓶，物品仍在各自桌上                    |
| 请让 robot_2 把棕桌上的水瓶放入垃圾桶。                                               | `water_bottle` 的 `inside` 包含 `trash_bin`，`held_by` 为空 |

<a id="handoff"></a>

### 02　Franka 与 Stretch 高架取瓶接力 · `high_shelf_transfer`

**配置与启动**　[configs/scenes/high_shelf_transfer.yaml](../configs/scenes/high_shelf_transfer.yaml)

```bash
python -B -m behavior_runtime check --scene configs/scenes/high_shelf_transfer.yaml &&
  bash behavior.sh start --scene configs/scenes/high_shelf_transfer.yaml
```

#### 机器人设置

| 实例 ID       | 型号和相机                         | 初始位置                 | `workspace.reachable_surfaces`         |
| ------------- | ---------------------------------- | ------------------------ | ---------------------------------------- |
| `franka_1`  | Franka Panda 固定臂，腕部相机      | `[-0.08, -0.86, 0.76]` | `high_shelf`、`handoff_table`        |
| `stretch_1` | Stretch 移动机器人，头部和腕部相机 | `[-0.45, 0, 0.02]`     | `handoff_table`、`destination_table` |

固定臂不能导航，Stretch 够不到高架，两者只能通过蓝色交接桌接力。场景没有容器，因此不提供 `place_in`。

#### 物品与工位

| 物体 ID               | 名称           | 初始位置                   | 用途                                            |
| --------------------- | -------------- | -------------------------- | ----------------------------------------------- |
| `arm_stand`         | 机械臂固定支架 | `[-0.08, -0.86, 0.3775]` | 固定障碍物，支撑机械臂                          |
| `shelf_back`        | 高架背板       | `[0.59, -1.10, 0.7325]`  | 固定障碍物                                      |
| `high_shelf`        | 高架           | `[0.45, -1.10, 1.4825]`  | 初始取物台面，仅 Franka 可操作                  |
| `water_bottle`      | 红色水瓶       | `[0.42, -1.10, 1.585]`   | 初始在高架上，唯一可抓物                        |
| `handoff_table`     | 蓝色交接桌     | `[0.42, -0.62, 0.255]`   | 两台机器人共同可达的台面，也是 Stretch 导航工位 |
| `destination_table` | 绿色目标桌     | `[-0.85, -0.62, 0.255]`  | 送达台面和 Stretch 导航工位                     |

#### 测试指令

> 请把高架上的水瓶送到客厅的绿色目标桌上，保持水瓶直立。

检查水瓶的 `on` 是否包含 `destination_table`、`held_by` 是否为空、倾角是否在 12° 以内。蓝桌的落点容差为 4.5 cm。固定臂放置时仅局部退开，返回待机姿态由独立的 `retract` 工具完成。可用 `get_gripper_state` 查看 `retracted`，确认机械臂是否已回到待机位。

[Franka 控制器](../robot_agents/franka_vlm_agent/robot/adapter.py) 根据物体包围盒和接触状态确定侧抓位姿，用 [Panda 运动学](../robot_agents/franka_vlm_agent/robot/motion.py) 在关节限位内规划运动，夹爪使用 `sticky` 辅助抓取。移动货架或更换瓶型后，需重查侧向净空、夹爪宽度与抓取姿态。重测前可[重置场景](api.md#reset)，再通过 `GET /scene` 确认水瓶回到 `high_shelf`。

<a id="hotel-turnover"></a>

### 03　客房清理与补给 · `hotel_turnover`

**配置与启动**　[configs/scenes/hotel_turnover.yaml](../configs/scenes/hotel_turnover.yaml)

```bash
python -B -m behavior_runtime check --scene configs/scenes/hotel_turnover.yaml &&
  bash behavior.sh start --scene configs/scenes/hotel_turnover.yaml
```

开始前，易拉罐在绿色桌，水瓶在高架，交接桌和回收台为空。

#### 机器人设置

| 实例 ID       | 型号和相机                         | 初始位置                 | 可操作台面                                                                                            |
| ------------- | ---------------------------------- | ------------------------ | ----------------------------------------------------------------------------------------------------------- |
| `franka_1`  | Franka Panda 固定臂，腕部相机      | `[-0.08, -0.86, 0.76]` | `high_shelf`、`handoff_table`                                                   |
| `stretch_1` | Stretch 移动机器人，头部和腕部相机 | `[-0.45, 0, 0.02]`     | `destination_table`、`return_table`、`handoff_table` |

#### 物品与工位

| 物体 ID               | 名称和用途                                 | 初始位置                   |
| --------------------- | ------------------------------------------ | -------------------------- |
| `arm_stand`         | 机械臂固定支架，固定障碍物                 | `[-0.08, -0.86, 0.3775]` |
| `shelf_back`        | 高架背板，固定障碍物                       | `[0.59, -1.10, 0.7325]`  |
| `high_shelf`        | 高架，顶面高 1.50 米，仅固定臂可操作       | `[0.45, -1.10, 1.4825]`  |
| `water_bottle`      | 水瓶，初始在高架上，可抓取                 | `[0.42, -1.10, 1.585]`   |
| `handoff_table`     | 蓝色交接桌，两台机器人共同可达             | `[0.42, -0.62, 0.255]`   |
| `destination_table` | 绿色目标桌，清空后接收水瓶                 | `[-0.85, -0.62, 0.255]`  |
| `can`               | 易拉罐，初始在绿色桌中央，可抓取           | `[-0.85, -0.62, 0.588]`  |
| `return_table`      | 橙色回收台，位于通道最左端，用于放置易拉罐 | `[-1.45, -0.62, 0.255]`  |

交接桌和绿色桌均设为 `single_slot`，每张桌一次只能容纳一件物品。绿色桌初始已有易拉罐。两张桌的放置中心容差均为 4.5 cm，水瓶最大倾角为 12°。

#### 测试指令

> 请清走客厅绿色桌上的易拉罐，送到回收台。再把高架上的新水瓶直立放在绿色桌中央。

观察最终易拉罐和水瓶的支撑面、是否仍被夹持，以及两台机器人的轨迹是否发生冲突。对照实验可要求“只把易拉罐移到回收台，保持水瓶不动”，比较两份模型生成的任务图。

<a id="dual-buffer-swap"></a>

### 04　双机器人物品交换 · [`dual_buffer_swap.yaml`](../configs/scenes/dual_buffer_swap.yaml)

```bash
bash behavior.sh start --scene configs/scenes/dual_buffer_swap.yaml
```

> 请交换蓝桌上的易拉罐和棕桌上的水瓶，完成后两个中转台都要清空。

两台 Stretch 分处通道两端。`robot_1` 从 `[-1.52, 0, 0.02]` 出发，只能操作蓝桌和两个中转台。`robot_2` 从 `[1.52, 0, 0.02]` 出发，只能操作棕桌和两个中转台。

| 从左至右的工位         | X 坐标（米） | 初始物品              | 交换后 |
| ---------------------- | -----------: | --------------------- | ------ |
| 蓝桌 `blue_table`    |       −1.20 | 易拉罐 `can`        | 水瓶   |
| 中转台 A `pad_left`  |       −0.45 | 空                    | 空     |
| 中转台 B `pad_right` |         0.45 | 空                    | 空     |
| 棕桌 `brown_table`   |         1.20 | 水瓶 `water_bottle` | 易拉罐 |

表中“交换后”对应本条用户指令。可检查两个中转台是否为空、最终支撑关系是否正确，以及轨迹中是否触发近距制动。控制器根据相对位置和速度制动，没有预设哪台机器人先通过。

<a id="inspection-delivery"></a>

### 05　智能巡检与配送 · [`inspection_delivery.yaml`](../configs/scenes/inspection_delivery.yaml)

```bash
bash behavior.sh start --scene configs/scenes/inspection_delivery.yaml
```

> 先看会议室门口的标识牌。绿色就送水，红色就停止配送并告诉我。看不清时也不要进入。

[TurtleBot](../robot_agents/turtlebot_vlm_agent/) `turtlebot_1` 从 `[-1, 0.92, 0.025]` 出发，巡检工位为 `sign_station`。标牌 `access_sign` 由前向 RGB 相机取三帧判色。Stretch `stretch_1` 从 `[-1.32, 0, 0.02]` 出发，可操作工作台 `supply_table` 和会议桌 `meeting_table`。水瓶 `water_bottle` 初始在工作台上。

启动时可用 `--variant green`、`--variant red` 或 `--variant gray` 指定标牌。`default` 采用场景里配置的初始颜色。以下命令用于红牌对照实验，执行前先停止已运行的服务。

```bash
bash behavior.sh start --scene configs/scenes/inspection_delivery.yaml --seed 40 --variant red
```

重置会恢复同一变体，不会轮换颜色。绿色、红色或无法识别对应的配送决策来自用户指令。只要求报告标牌颜色时，读出红色同样可以是成功的观察。条件要求通过子任务描述和前驱报告传递，调度器不会按颜色自动过滤节点。可分别检查判读、机器人决策和水瓶位置。

<a id="kitchen-preparation"></a>

### 06　厨房取物与备餐 · [`kitchen_preparation.yaml`](../configs/scenes/kitchen_preparation.yaml)

```bash
bash behavior.sh start --scene configs/scenes/kitchen_preparation.yaml
```

> 从储物柜取出牛奶，把牛奶和工作台上的矿泉水一起放到早餐桌，最后关好柜门。

[Fetch](../robot_agents/fetch_vlm_agent/) `fetch_1` 从 `[-0.30, 0.12, 0.015]` 出发，操作滑门柜 `kitchen_cabinet`。Stretch `stretch_1` 从 `[1.54, 0, 0.02]` 出发。早餐桌分为两个独立放置区。

| 机器人 | 可达表面 | 初始物品 |
| --- | --- | --- |
| Fetch | 柜内搁板 `cabinet_shelf`、蓝色工作台 `staging_table`、早餐桌左区 `breakfast_milk` | 搁板上有盒装牛奶 `milk_carton` |
| Stretch | 深棕色工作台 `supply_table`、早餐桌右区 `breakfast_water` | 工作台上有矿泉水 `water_bottle` |

柜内取放受滑门开度和净空限制。Fetch 的三个台面共用同一标定操作位，夹持物品时不能移动底盘。未要求经过特定台面，关门也不检查其他物品的配送进度。可单独测试“打开柜门再关上，不搬动物品”。

<a id="warehouse-transport"></a>

### 07　智能仓储物流 · [`warehouse_transport.yaml`](../configs/scenes/warehouse_transport.yaml)

```bash
bash behavior.sh start --scene configs/scenes/warehouse_transport.yaml
```

> 将高架上的商品运到出货区的绿色工作台，卸货后让运输机器人返回装货站。

| 实例 | 初始位置 | 可达表面或绑定设备 |
| --- | --- | --- |
| `franka_1` · Franka | `[-1.08, -0.86, 0.76]` | `high_shelf`、`freight_1_tray` |
| `freight_1` · [Freight](../robot_agents/freight_vlm_agent/) | `[-0.42, -0.70, 0.02]` | 车站 `dock_a`、`dock_b`，货盘 `freight_1_tray` |
| `stretch_1` · Stretch | `[1.35, 0, 0.02]` | `freight_1_tray`、`shipping_table` |

固定支架 `arm_stand` 和背板 `shelf_back` 在高架旁，`water_bottle` 初始在高架上。货盘随车移动，机械臂能否触及它取决于实时位置。Freight 可沿直线双向载货，行驶中核对货盘支撑、偏移和倾角。回到起始站是本例的用户要求。

<a id="collaborative-packing"></a>

### 08　多机器人协同装箱 · [`collaborative_packing.yaml`](../configs/scenes/collaborative_packing.yaml)

```bash
bash behavior.sh start --scene configs/scenes/collaborative_packing.yaml
```

> 收集高架上的饮用水和工作台上的饼干盒、易拉罐，将它们装入蓝色周转箱，再把整箱搬到出货台。

还可在同一初始布局提交只涉及水瓶的指令。

> 收集高架上的饮用水，将它装入蓝色周转箱，再把整箱搬到出货台。

| 实例 | 初始位置 | 可达表面 |
| --- | --- | --- |
| `franka_1` · Franka | `[-0.26, -0.86, 0.76]` | `high_shelf`、`water_pad` |
| `stretch_1` · Stretch | `[1.26, 0, 0.02]` | `cookie_table`、`can_table`、`food_pad`、`drink_pad` |
| `r1_1` · [R1](../robot_agents/r1_vlm_agent/) | `[-1.37, 0.04, 0.005]` | `water_pad`、`food_pad`、`drink_pad`、`packing_table`、`shipping_table` |

水瓶 `water_bottle` 在高架上，饼干盒 `cookie_box` 和罐子 `can` 分别在 `cookie_table` 和 `can_table` 上。箱体 `blue_tote` 位于 `packing_table`。高架旁还有支架 `arm_stand` 和背板 `shelf_back`。

R1 按实测支撑面、夹持宽度和箱内净空操作。夹箱时记录实际载荷，搬箱期间检查货物是否掉落。空箱、只装一件或装入多件都可搬运。两条指令应分开实验，重置后再执行第二条，比较计划涉及的物品和最终 `inside` 关系。对于单件任务，还应检查未请求的饼干盒与易拉罐有没有被移动。

<a id="live"></a>

## 3. 用 HTTP 提交和检查任务

`GET /robots` 查看机器人和任务，`GET /scene` 查看物体位置、所在台面 `on`、所在容器 `inside` 和夹持者 `held_by`。

```bash
curl -fsS "$API/robots" | jq 'to_entries[] | {id:.key,type:.value.type,busy:.value.busy,agent_task_id:.value.agent_task_id}'
curl -fsS "$API/scene" | jq '.objects[] | {id,name,roles,position_m,on,inside,held_by}'
```

将 `TASK` 替换为当前场景的测试指令。下例仅规划，改为 `plan_only:false` 即可规划并执行。每次提交都会重新规划并返回新的顶层任务 ID。

```bash
TASK='请让 robot_1、robot_2 并行观察各自的夹爪，最后由 robot_1 汇总所有结果。'
ID=$(jq -n --arg task "$TASK" '{task:$task,plan_only:true}' |
  curl -fsS "$API/tasks" -H 'Content-Type: application/json' -d @- |
  jq -er '.id') && echo "$ID"
```

用返回的 `ID` 查询任务图、节点结果和错误信息。

```bash
curl -fsS "$API/tasks/$ID" | jq '{id,scene_id,plan_only,status,plan,tasks,error}'
```

`planning` 或 `running` 时重复查询。`planned` 表示仅规划完成，`succeeded` 表示所有节点成功。搬运后还需核对物体位置和夹持状态。详见 [API 手册](api.md)。

<a id="snapshot"></a>

### 核对任务结束时的物体关系

`GET /scene` 返回当前画面对应的物体状态。若场景已经重置或执行过下一条指令，请查询该次任务的归档。下面的命令适用于默认记录目录，`ID` 是提交任务时返回的完整编号。

```bash
RUN="records/runs/$ID"
jq '{status,summary,error,snapshot_error}' "$RUN/result.json"
jq '.objects[] | {id,on,inside,held_by,position_m}' "$RUN/final_snapshot.json"
```

例如，单瓶装箱完成后，检查 `water_bottle` 的 `inside` 是否包含 `blue_tote`，箱子的 `on` 是否包含 `shipping_table`，并确认两者的 `held_by` 都为空。仅规划时没有机器人执行记录。若缺少终态快照，可先检查 `snapshot_error` 和当前会话日志。

<a id="edit"></a>

## 4. 修改场景后如何核对

- 全景相机的位置 `stream.camera_eye` 和目标点 `stream.camera_target` 使用世界坐标，单位为米。`stream.focal_length_mm` 是焦距。可先在[控制台](web-console.md)试调视角，确认门框没有遮挡关键工位，再写入 YAML 并重启。全景相机不会改变机器人头部或腕部相机的视角。
- 编辑[场景 YAML](../configs/scenes/) 的 `objects`、`robots` 和 `stream`。导航工位需配置 `navigation_station` 和 `approach`，移动物品后同步更新 `initial_relations`。单物品台面同时声明 `surface` 和 `single_slot`。
- `workspace.reachable_surfaces` 声明工作区，`workspace.bindings` 关联控制器依赖的实际设备。更名时同步更新绑定。调整几何尺寸后，需要重新验证夹爪净空、标定车道和相机视野。
- `type` 引用型号配置。参见 [Stretch](../configs/robot_types/stretch/robot.yaml)（[技能](../configs/robot_types/stretch/skills.yaml)）、[Franka](../configs/robot_types/franka/robot.yaml)（[技能](../configs/robot_types/franka/skills.yaml)）和[新型号接入教程](add-robot-vlm-agent.md)。

以下命令只做静态校验，不会启动或中断仿真。可达性和抓取效果需在仿真中验证。

```bash
for scene in configs/scenes/*.yaml; do
  python -B -m behavior_runtime check --scene "$scene" || break
done
```
