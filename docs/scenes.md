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

| 实例 ID     | 型号    | 初始位置             | 场景描述中的分工                 |
| ----------- | ------- | -------------------- | -------------------------------- |
| `robot_1` | Stretch | `[-0.85, 0, 0.02]` | 从左侧出发，负责蓝桌区域         |
| `robot_2` | Stretch | `[1.39, 0, 0.02]`  | 从右侧出发，负责棕桌和垃圾桶区域 |

两台 Stretch 的初始朝向均为 `[0, 0, 0, 1]`（xyzw），各有头部相机 `head` 和腕部相机 `wrist`。左右分工由 `description` 建议，`workspace` 未限制工位。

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

1. `franka_1` 从 1.50 米高架取瓶，放在交接桌中心 **4.5 厘米**范围内，松爪并撤臂。
2. 中心连续三帧确认放稳且固定臂已撤回后，`stretch_1` 才能接瓶并送往绿色桌。两次放置的倾角均不超过 **12°**。

最终水瓶的 `on` 应包含 `destination_table`，`held_by` 为空。可用[自动验收](#verify)检查两段搬运，详见[高架接力与录像](high-shelf-transfer.md)。

<a id="hotel-turnover"></a>

### 03　客房清理与补给 · `hotel_turnover`

**配置与启动**　[configs/scenes/hotel_turnover.yaml](../configs/scenes/hotel_turnover.yaml)

```bash
python -B -m behavior_runtime check --scene configs/scenes/hotel_turnover.yaml &&
  bash behavior.sh start --scene configs/scenes/hotel_turnover.yaml
```

开始前，易拉罐在绿色桌，水瓶在高架，交接桌和回收台为空。

#### 机器人设置

| 实例 ID       | 型号和相机                         | 初始位置                 | 可操作台面与分工                                                                                            |
| ------------- | ---------------------------------- | ------------------------ | ----------------------------------------------------------------------------------------------------------- |
| `franka_1`  | Franka Panda 固定臂，腕部相机      | `[-0.08, -0.86, 0.76]` | 从 `high_shelf` 取瓶，直立放到 `handoff_table` 并撤臂                                                   |
| `stretch_1` | Stretch 移动机器人，头部和腕部相机 | `[-0.45, 0, 0.02]`     | 从 `destination_table` 取罐送至 `return_table`，之后从 `handoff_table` 接瓶送回 `destination_table` |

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

交接桌和绿色桌均设为 `single_slot`，每张桌一次只放一件物品。绿色桌有罐时，送水节点的 `depends_on` 必须包含清桌和备水两个节点。

#### 测试指令

> 请清走客厅绿色桌上的易拉罐，送到回收台。再把高架上的新水瓶直立放在绿色桌中央。

| 子任务 | 执行者        | 启动条件                   | 成功条件                               |
| ------ | ------------- | -------------------------- | -------------------------------------- |
| 清桌   | `stretch_1` | 可与备水同时开始           | 易拉罐在回收台，夹爪已松开             |
| 备水   | `franka_1`  | 可与清桌同时开始           | 水瓶在交接桌中央直立放稳，固定臂已撤回 |
| 送水   | `stretch_1` | 清桌和备水均已通过放置校验 | 水瓶在绿色桌中央直立放稳，交接桌为空   |

三次放置均需连续三帧稳定。水瓶在交接桌和绿色桌上的中心偏差均不超过 **4.5 厘米**，倾角不超过 **12°**。最终两件物品的 `held_by` 都应为空。

**冲突测试**　在初始布局下选择「仅规划」，输入「请保持绿色目标桌上的易拉罐原位不动，把高架水瓶也放在绿色目标桌正中央。」中心应拒绝计划。

不启动仿真时，可用 `python -B -m unittest tests.test_hotel_turnover` 测试依赖和放置失败处理。

<a id="verify"></a>

### 02、03 自动验收

在初始布局下，按场景任选一条命令。[验收脚本](../tests/verify_handoff.py)会**提交新任务并实际执行**。已有执行记录时，直接跳到离线验收。

```bash
# 02 高架取瓶接力
python -B -m tests.verify_handoff --api "$API" --submit
```

```bash
# 03 客房清理与补给
python -B -m tests.verify_handoff --scene hotel_turnover --api "$API" --submit --video
```

两条命令均可选用 `--video`，录像保存到 `records/runs/$ID/overview.mp4`。离线验收时，将顶层任务 ID 存入 `ID`。

```bash
python -B -m tests.verify_handoff "$ID" --offline
```

脚本核对取放轨迹、交接顺序和放置结果。03 还检查清桌与备水的执行时间是否重叠、送水是否等待两项校验，以及两件物品的最终位置。输出 `"verified": true` 表示通过。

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

两车并行将物品送到近端中转台，放稳后导航退回各自原桌。两车均归位后，左车先取回水瓶。左车回到蓝桌后，右车才进通道取罐。检查四次放置、退回工位和底盘轨迹，确认未触发近距制动。

<a id="inspection-delivery"></a>

### 05　智能巡检与配送 · [`inspection_delivery.yaml`](../configs/scenes/inspection_delivery.yaml)

```bash
bash behavior.sh start --scene configs/scenes/inspection_delivery.yaml
```

> 先看会议室门口的标识牌。绿色就送水，红色就停止配送并告诉我。看不清时也不要进入。

[TurtleBot](../robot_agents/turtlebot_vlm_agent/) `turtlebot_1` 从 `[-1, 0.92, 0.025]` 驶到门口巡检点 `sign_station`，用前向 RGB 相机连续三次读取 `access_sign`，随后退回等待位。Stretch `stretch_1` 从 `[-1.32, 0, 0.02]` 出发，获准后把工作台 `supply_table` 的 `water_bottle` 送到会议桌 `meeting_table`。

| 场景状态                   | 预期结果                                   |
| -------------------------- | ------------------------------------------ |
| 启动，绿色                 | 读牌且停车让行后才可取瓶，最终水瓶在会议桌 |
| 第一次重置，红色           | 拒绝配送，说明禁入原因                     |
| 第二次重置，灰色模拟不可读 | 拒绝配送，说明无法确认                     |

每次[重置](api.md#reset)切换一次，第三次回到绿色。拒送时巡检节点应报告原因，任务显示 `failed`，配送节点为 `skipped`，水瓶仍在工作台。门口由巡检点和标牌表示。

<a id="kitchen-preparation"></a>

### 06　厨房取物与备餐 · [`kitchen_preparation.yaml`](../configs/scenes/kitchen_preparation.yaml)

```bash
bash behavior.sh start --scene configs/scenes/kitchen_preparation.yaml
```

> 从储物柜取出牛奶，把牛奶和工作台上的矿泉水一起放到早餐桌，最后关好柜门。

[Fetch](../robot_agents/fetch_vlm_agent/) `fetch_1` 从 `[-0.30, 0.12, 0.015]` 出发，操作滑门柜 `kitchen_cabinet`。Stretch `stretch_1` 从 `[1.54, 0, 0.02]` 出发。早餐桌分为两个独立放置区。

| 物品                     | 起点                       | 中转与目标                                     |
| ------------------------ | -------------------------- | ---------------------------------------------- |
| 盒装牛奶 `milk_carton` | 柜内搁板 `cabinet_shelf` | 暂存台 `staging_table` → `breakfast_milk` |
| 矿泉水 `water_bottle`  | 工作台 `supply_table`    | `breakfast_water`，随后 Stretch 退回工作台   |

开柜取奶和送水可并行。牛奶暂存、矿泉水放稳且 Stretch 退出后，Fetch 才能送奶。关门前用 `get_cabinet_state` 核对 `milk_ready` 和 `water_ready` 均为真。最终两件物品均已释放，`door_closed=true`。

<a id="warehouse-transport"></a>

### 07　智能仓储物流 · [`warehouse_transport.yaml`](../configs/scenes/warehouse_transport.yaml)

```bash
bash behavior.sh start --scene configs/scenes/warehouse_transport.yaml
```

> 将高架上的商品运到出货区的绿色工作台，卸货后让运输机器人返回装货站。

| 实例                                             | 初始位置                 | 分工                                                                      |
| ------------------------------------------------ | ------------------------ | ------------------------------------------------------------------------- |
| `franka_1` · Franka                           | `[-1.08, -0.86, 0.76]` | 从 `high_shelf` 取 `water_bottle`，装上货盘 `freight_1_tray` 并撤臂 |
| `freight_1` · [Freight](../robot_agents/freight_vlm_agent/) | `[-0.42, -0.70, 0.02]` | 在 `dock_a` 空车对接，带货驶至 `dock_b`，卸货后空车返回               |
| `stretch_1` · Stretch                         | `[1.35, 0, 0.02]`      | 从停稳的货盘取瓶，送到 `shipping_table` 后收臂                          |

固定支架 `arm_stand` 和背板 `shelf_back` 位于装货区。验收时核对两站停车和制动、货盘相对位置及运输期间的支撑。最终水瓶在出货台，货盘为空，Freight 停回 A 站。

<a id="collaborative-packing"></a>

### 08　多机器人协同装箱 · [`collaborative_packing.yaml`](../configs/scenes/collaborative_packing.yaml)

```bash
bash behavior.sh start --scene configs/scenes/collaborative_packing.yaml
```

> 收集高架上的饮用水和工作台上的饼干盒、易拉罐，将它们装入蓝色周转箱，再把整箱搬到出货台。

| 实例                              | 初始位置                 | 物品与工位                                                                                                |
| --------------------------------- | ------------------------ | --------------------------------------------------------------------------------------------------------- |
| `franka_1` · Franka            | `[-0.26, -0.86, 0.76]` | 高架 `high_shelf` 的水瓶 `water_bottle` → `water_pad`                                              |
| `stretch_1` · Stretch          | `[1.26, 0, 0.02]`      | `cookie_table` 的 `cookie_box` → `food_pad`，`can_table` 的 `can` → `drink_pad`，再退回罐桌 |
| `r1_1` · [R1](../robot_agents/r1_vlm_agent/) | `[-1.37, 0.04, 0.005]` | 将三件商品依次装入 `packing_table` 上的 `blue_tote`，双臂搬至 `shipping_table`                      |

高架区另有支架 `arm_stand` 和背板 `shelf_back`。两台供料机器人退出后，R1 按水瓶、饼干盒、易拉罐的顺序装箱，抓盒前按盒子朝向转腕。每装一件复核箱内全部商品的 `inside` 关系。三件齐全后才可双臂搬箱。最终箱体应在出货台放稳，商品齐全且全部松爪。

### 04–08 协作检查点

这些专用场景按完整任务验收。控制台「填入示例」提供对应指令。中心按 YAML 的 `checkpoints` 核对机器人、依赖和放置目标，子任务上报后再核对实际动作和现场状态。检查点不满足时停止后续派发。再次测试前请先重置。

也可在服务就绪后用[验收脚本](../tests/verify_cooperation.py)提交示例并核对归档。把场景 ID 换成当前场景。录像需要 `ffmpeg`，不录像可省略 `--video`。

```bash
python -B -m tests.verify_cooperation --scene dual_buffer_swap --api "$API" --submit --video
```

已有任务可直接运行 `python -B -m tests.verify_cooperation "$ID" --offline`，自定义归档目录时加 `--records 路径`。05 拒送时应同时看到 `verified: true` 和 `outcome: refused`。

2026-12-28 在 5090 服务器上复核了 04–08。08 的整箱平移共 181 帧，三件商品全程在箱内，放稳后箱体距出货台中心约 4.1 毫米。各场景的任务 ID 和归档目录见[验收记录](../SCENES_04_08_PROGRESS.md)。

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

<a id="edit"></a>

## 4. 修改场景后如何核对

- 编辑[场景 YAML](../configs/scenes/) 的 `objects`、`robots` 和 `stream`。导航工位需配置 `navigation_station` 和 `approach`，移动物品后同步更新 `initial_relations`。单物品台面同时声明 `surface` 和 `single_slot`。
- `type` 引用型号配置。参见 [Stretch](../configs/robot_types/stretch/robot.yaml)（[技能](../configs/robot_types/stretch/skills.yaml)）、[Franka](../configs/robot_types/franka/robot.yaml)（[技能](../configs/robot_types/franka/skills.yaml)）和[新型号接入教程](add-robot-vlm-agent.md)。

以下命令只做静态校验，不会启动或中断仿真。可达性和抓取效果需在仿真中验证。

```bash
for scene in configs/scenes/*.yaml; do
  python -B -m behavior_runtime check --scene "$scene" || break
done
```
