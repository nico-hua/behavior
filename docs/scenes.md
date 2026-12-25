# 仿真场景手册

[场景配置目录](../configs/scenes/) 目前提供三种布局。三者都使用 OmniGibson 的 `Rs_int` 房间，只加载原场景的地板，再由 YAML 放置物体和机器人。下表的物体数只统计 `objects`，不含地板和机器人。

| 场景 ID | 机器人 | 物体数 | 适合验证 | 配置文件 |
| --- | --- | ---: | --- | --- |
| [rs_int](#single)（默认） | `robot_1` · Stretch | 5 | 单机导航、桌面抓取、投放入桶 | [rs_int.yaml](../configs/scenes/rs_int.yaml) |
| [rs_int_dual](#dual) | `robot_1`、`robot_2` · 两台 Stretch | 5 | 并行观察、分区操作、汇总结果 | [rs_int_dual.yaml](../configs/scenes/rs_int_dual.yaml) |
| [high_shelf_transfer](#handoff) | `franka_1` · Franka Panda，`stretch_1` · Stretch | 6 | 固定臂取高处水瓶，移动机器人接力送达 | [high_shelf_transfer.yaml](../configs/scenes/high_shelf_transfer.yaml) |

[启动与停止](#launch) · [物体和机器人清单](#catalog) · [检查现场与提交任务](#live) · [修改场景](#edit) · [任务控制台](web-console.md)

<a id="launch"></a>

## 1. 启动、停止和切换场景

以下命令在 Linux 服务器的同一个 Bash 终端执行。首次部署按[模型配置说明](../README.md#模型配置)填写仓库根目录的 `.env`。默认分别读取 `PLANNER_*` 和 `VLM_*`。

```bash
cd /home/yousatech/behavior
conda activate behavior
API=http://127.0.0.1:18080
bash behavior.sh status
```

### 启动

看到 `Not running` 后，从下面三条命令中**只执行一条**。脚本默认使用 GPU 1，可在所选命令末尾加 `--gpu 0`。同一场景的所有机器人随服务一起启动。

以下命令启用[局域网任务控制台](http://10.192.48.203:18080/)。`--lan 10.192.48.203/24` 允许本机和 `10.192.48.0/24` 网段的客户端访问中心 API 和网页。**服务无用户鉴权，请仅在可信网段启用**。若仅需本机访问，去掉 `--lan 10.192.48.203/24`，浏览器打开 [http://127.0.0.1:18080/](http://127.0.0.1:18080/)。`--webrtc-ip` 单独指定视频连接地址。

**单台 Stretch**。省略 `--scene` 时也会加载这个场景。

```bash
bash behavior.sh start --scene configs/scenes/rs_int.yaml --lan 10.192.48.203/24 --webrtc-ip 10.192.48.203
```

**双台 Stretch**

```bash
bash behavior.sh start --scene configs/scenes/rs_int_dual.yaml --lan 10.192.48.203/24 --webrtc-ip 10.192.48.203
```

**Franka 与 Stretch 高架接力**

```bash
bash behavior.sh start --scene configs/scenes/high_shelf_transfer.yaml --lan 10.192.48.203/24 --webrtc-ip 10.192.48.203
```

### 确认就绪

`Running PID` 只说明进程已经启动。首次加载 Isaac Sim 需要时间。在[任务控制台](web-console.md)顶部核对场景名称和就绪状态，也可以用以下命令检查。

```bash
bash behavior.sh status
curl -fsS "$API/health" | jq '{scene_id,session,simulation_ready,planner_configured,agent_configured,ready,busy,active_task_id}'
```

核对 `scene_id` 与所选配置一致，等待 `ready=true` 且 `busy=false` 再提交任务。若长时间未就绪，查看 `runtime/behavior.log` 和 `records/sessions/<session>/console.log`。

使用 **Isaac Sim WebRTC Streaming Client** 连接 `10.192.48.203`。默认信令端口为 TCP `49100`，媒体端口为 UDP `47998`。以下命令显示当前会话实际使用的地址和端口。

```bash
curl -fsS "$API/stream" | jq '{extension_enabled,server,signal_port,media_port}'
```

### 停止或切换

先查看上面的 `busy` 和 `active_task_id`。停止服务会取消正在执行的任务，并关闭该服务启动的仿真。需要保留本次执行结果时，先等任务结束。

```bash
bash behavior.sh stop
```

停止请求是异步的。再次检查进程，直到显示 `Not running`，再执行目标场景的启动命令。对运行中的服务重复执行 `start` 会保留原场景。

```bash
bash behavior.sh status
```

只想把物体和机器人恢复到当前场景的初始状态时，可以[重置场景](api.md#reset)。重置不重新读取 YAML，切换场景或应用配置修改需要停止后重新启动。

<a id="catalog"></a>

## 2. 场景中的物体和机器人

下表使用 YAML 中的初始世界坐标 `[x, y, z]`，单位为米。坐标表示物体的配置位置，例如高架的中心高度是 1.4825 米，顶面高度是 1.50 米。物体受重力稳定后或任务执行后，实际位置请查 `GET /scene`。

<a id="single"></a>

### rs_int · 单台 Stretch

`robot_1` 从 `[-0.85, 0, 0.02]` 出发，带头部相机 `head` 和腕部相机 `wrist`。可以导航到蓝桌、棕桌和垃圾桶，在桌面抓取物品、放到另一张桌子或投入垃圾桶。当前技能不支持从桶里取回物品。

**示例指令**　请把蓝桌上的易拉罐放进垃圾桶。

<a id="dual"></a>

### rs_int_dual · 两台 Stretch

| 实例 ID | 型号 | 初始位置 | 场景描述中的分工 |
| --- | --- | --- | --- |
| `robot_1` | Stretch | `[-0.85, 0, 0.02]` | 从左侧出发，负责蓝桌区域 |
| `robot_2` | Stretch | `[1.39, 0, 0.02]` | 从右侧出发，负责棕桌和垃圾桶区域 |

两台机器人各有独立的头部和腕部相机。左右分工写在 `description` 中，未设置 `workspace` 硬性限制，两台机器人都能选择三个导航工位。并行任务宜使用不同物品和工位，经过同一条通道时应错开。运行时会检查资源冲突并在底盘过近时制动，仍需规划好行进次序。

**示例指令**　让两台机器人各自观察夹爪，最后由 robot_1 汇总两份结果。

### 单机与双机的物体对照

两个场景的物体 ID 相同。双机布局将蓝桌和易拉罐向左移动了 0.36 米，并把水瓶移到棕桌中心。

| 物体 ID | 名称和用途 | `rs_int` 初始位置 | `rs_int_dual` 初始位置 |
| --- | --- | --- | --- |
| `blue_table` | 蓝桌，固定台面和导航工位 | `[-0.09, -0.62, 0.25]` | `[-0.45, -0.62, 0.25]` |
| `can` | 易拉罐，初始在蓝桌上，可抓取 | `[-0.09, -0.62, 0.578]` | `[-0.45, -0.62, 0.578]` |
| `brown_table` | 棕桌，固定台面和导航工位 | `[0.42, -0.62, 0.255]` | `[0.42, -0.62, 0.255]` |
| `water_bottle` | 水瓶，初始在棕桌上，可抓取 | `[0.55, -0.62, 0.595]` | `[0.42, -0.62, 0.595]` |
| `trash_bin` | 垃圾桶，固定容器和导航工位 | `[0.92, -0.62, 0.2]` | `[0.92, -0.62, 0.2]` |

<a id="handoff"></a>

### high_shelf_transfer · 高架取瓶接力

| 实例 ID | 型号和相机 | 初始位置 | `workspace.reachable_surfaces` |
| --- | --- | --- | --- |
| `franka_1` | Franka Panda 固定臂，腕部相机 | `[-0.08, -0.86, 0.76]` | `high_shelf`、`handoff_table` |
| `stretch_1` | Stretch 移动机器人，头部和腕部相机 | `[-0.45, 0, 0.02]` | `handoff_table`、`destination_table` |

| 物体 ID | 名称 | 初始位置 | 用途 |
| --- | --- | --- | --- |
| `arm_stand` | 机械臂固定支架 | `[-0.08, -0.86, 0.3775]` | 固定障碍物，支撑机械臂 |
| `shelf_back` | 高架背板 | `[0.59, -1.10, 0.7325]` | 固定障碍物 |
| `high_shelf` | 高架 | `[0.45, -1.10, 1.4825]` | 初始取物台面，仅 Franka 可操作 |
| `water_bottle` | 红色水瓶 | `[0.42, -1.10, 1.585]` | 初始在高架上，唯一可抓物 |
| `handoff_table` | 蓝色交接桌 | `[0.42, -0.62, 0.255]` | 两台机器人共同可达的台面，也是 Stretch 导航工位 |
| `destination_table` | 绿色目标桌 | `[-0.85, -0.62, 0.255]` | 送达台面和 Stretch 导航工位 |

**示例指令**　请把高架上的水瓶送到客厅的绿色目标桌上，保持水瓶直立。

1. `franka_1` 从高架侧面抓取水瓶，放到交接桌中心附近，松爪并撤臂。
2. 中心确认水瓶放稳、机械臂撤回后，才允许 `stretch_1` 去交接桌取瓶并送往目标桌。

交接桌要求落点距桌面中心不超过 **4.5 厘米**，两次放置的瓶身倾角上限均为 **12°**。场景中没有容器，因此 Stretch 在这个场景不会获得 `place_in` 工具。详见[高架接力验收与录像](high-shelf-transfer.md)。

<a id="live"></a>

## 3. 检查现场与提交任务

在控制台的「仿真现场」查看全景图，切换「机器人」和「物体」核对当前状态。把对应场景的示例指令填入「新任务」，选择「仅规划」检查任务图，或选择「规划并执行」实际操作仿真。查看历史任务时，现场画面仍属于当前会话。详见[控制台使用说明](web-console.md)。

如需使用命令行，以下示例在服务器执行。

`GET /robots` 查看实例、类型和当前任务。`GET /scene` 查看物体的位置、所在台面 `on`、所在容器 `inside` 和夹持者 `held_by`。

```bash
curl -fsS "$API/robots" | jq 'to_entries[] | {id:.key,type:.value.type,busy:.value.busy,agent_task_id:.value.agent_task_id}'
curl -fsS "$API/scene" | jq '.objects[] | {id,name,roles,position_m,on,inside,held_by}'
```

下面以双机观察为例，先只生成任务图。将 `TASK` 换成当前场景的示例指令。需要实际执行时，将 `plan_only:true` 改为 `plan_only:false` 并重新提交。每次提交都会获得新的任务 ID。

```bash
TASK='让两台机器人各自观察夹爪，最后由 robot_1 汇总两份结果。'
ID=$(jq -n --arg task "$TASK" '{task:$task,plan_only:true}' |
  curl -fsS "$API/tasks" -H 'Content-Type: application/json' -d @- |
  jq -er '.id') && echo "$ID"
```

```bash
curl -fsS "$API/tasks/$ID" | jq '{id,status,plan,tasks,error}'
```

若状态仍为 `planning` 或 `running`，重复最后一条查询。查看执行事件、取消任务和读取相机画面请参考 [API 手册](api.md)。

<a id="edit"></a>

## 4. 修改场景后如何核对

- 改场景布局时编辑 [configs/scenes](../configs/scenes/) 中对应 YAML 的 `objects`、`robots` 和 `stream`。添加导航工位时同时设置 `navigation_station` 角色和 `approach`。移动物品后同步更新 `initial_relations`。
- 机器人实例通过 `type` 引用型号。相机和控制器见 [Stretch](../configs/robot_types/stretch/robot.yaml)、[Franka](../configs/robot_types/franka/robot.yaml) 的型号文件。工具及限制见 [Stretch 技能](../configs/robot_types/stretch/skills.yaml)和 [Franka 技能](../configs/robot_types/franka/skills.yaml)。
- 新增型号参见 [VLM Agent 接入教程](add-robot-vlm-agent.md)。新增场景时同步更新本页索引、启动命令、机器人和物体清单。

下面的命令逐个校验场景文件，打印场景 ID、物体、机器人和型号。它不会启动 GPU 仿真，也不会中断当前会话。物理可达性和夹持效果仍需在仿真中验证。

```bash
for scene in configs/scenes/*.yaml; do
  python -B -m behavior_runtime check --scene "$scene" || break
done
```
