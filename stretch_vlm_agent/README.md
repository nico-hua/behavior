# Stretch 交互式仿真服务

> 本文介绍旧版独立服务。多机器人统一场景、中心 API 和 WebRTC 的启动与调用请看[根目录说明](../README.md)。两套入口会占用相同端口，请勿同时启动。

Stretch 在 OmniGibson 场景中运行。通过同一个 HTTP 入口，可以向 VLM Agent 提交自然语言任务，也可以直接控制机器人。工作站上的 Isaac Sim WebRTC Streaming Client 可用来观看同一场景。

| 想做什么                                             | 文档                                 |
| ---------------------------------------------------- | ------------------------------------ |
| 下发或查询任务，读取场景、位姿和相机，执行技能或重置 | [HTTP 接口与 curl 示例](docs/API.md)  |
| 理解组件、一次任务的完整执行流程和数据归档           | [整体设计](docs/DESIGN.md)            |
| 配置模型、启动 Agent、查看消息原图或录制任务         | [Agent 使用指南](docs/AGENT_GUIDE.md) |
| 增减场景物品、更换模型或摆位、验证重置与技能         | [场景修改指南](docs/SCENE_CHANGES.md) |

以下命令均在服务器 Bash 中执行，项目根目录为 `/home/yousatech/behavior/stretch_vlm_agent`。

## 场景

服务加载 OmniGibson 的 `Rs_int` 房间。启动时，蓝桌（`blue_table`）上放一个易拉罐（`can`）。棕桌（`brown_table`）上有一瓶水（`water_bottle`），桌旁设有垃圾桶（`trash_bin`）。蓝桌、棕桌和垃圾桶是三个导航工位。易拉罐和水瓶可用 `pick` 抓取。相机对准机器人和两个工作台，便于同时观察底盘移动、抓取和落物。

## 机器人和任务

Stretch（`robot_1`）使用差速底盘、升降与伸缩臂、双指夹爪。`navigate` 通过场景的可通行地图规划路径并接近目标。到达桌边后，`move_base` 可沿车身前后微调位置，`rotate_base` 可原地左右微调朝向。抓取使用 `sticky` 接触辅助模式，夹爪接触并合拢后由仿真维持夹持，松开后物品继续受重力与接触作用。机器人以 30 Hz 接收控制，物理仿真以 120 Hz 推进。

| 任务     | 操作顺序                                         | 可核对的物理结果                                           |
| -------- | ------------------------------------------------ | ---------------------------------------------------------- |
| 水瓶入桶 | 导航到棕桌 → 对齐并抓起水瓶 → 导航到垃圾桶 → 放入桶内   | 夹爪已释放，水瓶在桶内，易拉罐仍在蓝桌上                   |
| 单罐入桶 | 导航到蓝桌 → 对齐并抓起易拉罐 → 导航到垃圾桶 → 放入桶内   | 放置后夹爪已释放，罐子满足 `Inside`                      |
| 单罐上桌 | 导航到蓝桌 → 对齐并抓起易拉罐 → 导航到棕桌 → 放到台面 | 夹爪已释放，罐子停在棕桌面，可核对画面、包围盒和 `OnTop` |

场景启动后等待外部指令。上表以初始摆位为例。物品移动后，先观察它当前在哪张桌上，再导航到该桌。两次请求之间，底盘保持零速度命令，手臂和夹爪保持上一次的设定，物理仿真和画面持续更新。

## VLM 观测接口

用 `look` 调节头部水平角和俯仰角，或直接用无参数的 `look_at_gripper` 将头部转向夹爪工作区。动作完成后，请求 `GET /cameras/head` 获取头部 JPEG。`GET /cameras/wrist` 提供夹爪附近的视角。`GET /scene/objects` 返回场景物体信息，`GET /robot/pose` 返回底盘的世界坐标和朝向。各项操作的请求示例和响应字段见[HTTP 接口文档](docs/API.md)。

## 项目文件

| 文件或目录                     | 用途                                                            |
| ------------------------------ | --------------------------------------------------------------- |
| `agent/`                     | 系统提示词、ReAct 循环、工具定义与执行、任务持久化              |
| `robot/`                     | 场景、技能控制器、物理仿真、摄像头与 WebRTC                     |
| `api/`                       | 统一的 FastAPI 路由、机器人操作队列及 Agent 私有通信            |
| `test/`                      | 单元测试、接口测试及需要独立仿真的物理回归脚本                  |
| `tools/record_trial.py`      | 提交任务并录制全景、头部和腕部视频                              |
| `records/tasks/<任务ID>/`    | 单次任务的提交信息、结果、消息、图片、机器人动作证据及可选录像  |
| `records/sessions/<会话ID>/` | 整个仿真会话的日志，覆盖多个任务和直接调用机器人接口的操作      |
| `runtime/`                   | PID、锁、Agent 套接字、实时全景和指向当前会话的 `latest` 链接 |

## 服务管理

在 5090 服务器的 Bash 中进入项目目录。启动脚本会激活已有的 `behavior` 环境，并与原 Demo 共用 GPU 1 的运行锁。

```bash
cd /home/yousatech/behavior/stretch_vlm_agent
./service.sh start
./agent_service.sh start
./service.sh status
```

状态中 `ready` 为 `true` 表示场景已加载，`busy` 为 `false` 时可以提交技能或场景重置。机器人和 Agent 在服务器上共用的 HTTP 地址为 `http://127.0.0.1:18765`。在工作站的 **Isaac Sim WebRTC Streaming Client** 中连接 `10.192.48.203` 即可观看，信令使用 TCP 49100，媒体使用 UDP 47998。

在服务空闲时，用场景管理命令 `POST /reset` 可以在同一进程里重做演示。重置成功后，Stretch 回到启动时的待命位姿，底盘静止、伸缩臂收回、夹爪张开，易拉罐回到蓝桌，水瓶回到棕桌。可通过 `GET /scene/objects` 查看两件物品重置后的位姿。WebRTC 客户端可保持连接。

在服务器的 Bash 中，下面两种用法任选一种。每种都会提交一次重置。

**只发送重置请求**

```bash
curl --noproxy '*' -sS -X POST http://127.0.0.1:18765/reset | jq
```

**发送重置并自动等待结果**。整段复制执行，命令会保存本次请求的 ID，然后每秒查询一次，直到收到最终状态。

```bash
API=http://127.0.0.1:18765
reset_reply=$(curl --noproxy '*' -sS -X POST "$API/reset")
if reset_id=$(jq -er '.id // empty' <<< "$reset_reply"); then
    printf '重置 ID: %s\n' "$reset_id"
    while true; do
        result=$(curl --noproxy '*' -fsS --max-time 5 "$API/actions/$reset_id") || break
        status=$(jq -er '.status' <<< "$result") || break
        case "$status" in
            queued|running) sleep 1 ;;
            *) jq '{id, status, reset_count: .result.reset_count, error}' <<< "$result"; break ;;
        esac
    done
else
    printf '%s\n' "$reset_reply" >&2
fi
```

状态变为 `succeeded` 后即可开始下一轮。如果已有操作在排队或执行，服务会返回 HTTP 409。重置和动作查询的返回字段见[HTTP 接口文档](docs/API.md)。

查看本次启动和仿真日志：

```bash
tail -f runtime/latest/console.log
```

执行技能后，`runtime/latest/skill_events.jsonl` 保存技能的开始、执行和终态。`runtime/latest/physical_checks.jsonl` 的 `before.objects` 与 `after.objects` 按物品 ID 记录坐标、持有状态、所在桌面及是否位于垃圾桶内。两份日志可以按 `skill_id` 对照。场景重置的物理核验和失败原因单独保存在 `runtime/latest/reset_events.jsonl`。当前会话成功重置的次数可查 `GET /status` 中的 `state.reset_count`。

结束本次会话时执行：

```bash
./service.sh stop
```

机器人每次启动时新建会话目录。单次任务的归档按照任务 ID 查找。可在 `http://127.0.0.1:18765/docs` 查看 HTTP 接口，模型健康状态使用 `GET /agent/health`。

可单独运行接口与重置回归测试：

```bash
/home/yousatech/miniconda3/envs/behavior/bin/python -B -m unittest discover -s test -t . -v
```
