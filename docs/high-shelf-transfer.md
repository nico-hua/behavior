# Franka 与 Stretch 高架取瓶

用户只需说“请把高架上的水瓶送到客厅的绿色目标桌上，保持水瓶直立”。中心读取实时物体关系和每台机器人的可达台面。固定臂和移动机器人都能操作蓝色交接桌，因此可以分两段搬运。

| 实例 | 可操作表面 | 相机 | 本次分工 |
|---|---|---|---|
| `franka_1` | `high_shelf`、`handoff_table` | 腕部 | 侧抓、退离高架、放稳、撤回 |
| `stretch_1` | `handoff_table`、`destination_table` | 头部和腕部 | 接近交接桌、接取、持瓶导航、送达 |

## 在服务器运行

```bash
cd /home/yousatech/behavior
conda activate behavior
API=http://127.0.0.1:18080
SCENE=configs/scenes/high_shelf_transfer.yaml
python -B -m behavior_runtime check --scene "$SCENE"
bash behavior.sh status
```

按[模型配置](../README.md#模型配置)和[公共启动参数](../README.md#公共启动参数)填写根目录的 `.env`。若修改了 HTTP 端口，同步调整 `API`。若服务已在运行，先查 `curl -fsS "$API/health" | jq .`。如果已加载 `high_shelf_transfer` 且未修改配置，可直接进入下一节。更换场景或配置时应等任务结束，再用 `bash behavior.sh stop` 停止旧进程，等 `status` 显示停止后启动。

```bash
bash behavior.sh start --scene "$SCENE"
curl -fsS "$API/health" | jq '{scene_id,ready,planner_configured,agent_configured,busy,active_task_id,stream}'
```

等待 `ready=true`。使用 Isaac Sim WebRTC Streaming Client 连接 `10.192.48.203`，信令使用 TCP 49100，媒体使用 UDP 47998。全景相机由场景的 `stream` 配置控制。

## 下发、录像与验收

确认水瓶在高架上。如果已完成上一轮搬运，先按下一节重置。下面一条命令会通过中心 API 的 `POST /tasks` 发送自然语言指令，等待实际执行，在任务目录生成 `overview.mp4`，然后检查归档。

```bash
python -B -m tests.verify_handoff --api "$API" --submit --video
```

录像使用 FFmpeg 将全景采样帧按 6 fps 编码，播放时间与服务器实际耗时不同。省略 `--video` 可跳过录制。也可以使用[接口手册中的 curl](api.md#tasks)提交任务，避免重复提交同一条指令。

脚本先打印顶层 `run_id`。查询已有任务时可用以下命令，不会重新下发动作。

```bash
ID=替换为顶层任务ID
curl -fsS "$API/tasks/$ID" | jq '{status,plan,tasks,error}'
python -B -m tests.verify_handoff "$ID" --offline
ls -lh "records/runs/$ID/"
```

离线验收读取 DAG、两份 Agent 上报、消息与相机图片、动作前后物体关系、逐步轨迹和两次放置检查，确认 Stretch 接取晚于 Franka 的最后一次交接校验，并在导航到目的地时保持夹持。返回 `verified: true` 表示这些条件均满足。

## 下一轮前重置

重置会恢复整个仿真会话的启动快照，保留任务档案。仅在没有任务执行时操作。

```bash
RESET=$(curl -fsS -X POST "$API/reset" | jq -er .id)
while true; do
  RESULT=$(curl -fsS "$API/resets/$RESET") || break
  case "$(jq -r .status <<<"$RESULT")" in
    queued|running) sleep 1 ;;
    *) jq '{status,result,error}' <<<"$RESULT"; break ;;
  esac
done
curl -fsS "$API/scene" | jq '.objects[] | select(.id=="water_bottle") | {on,held_by}'
```

应看到 `succeeded`，水瓶的 `on` 包含 `high_shelf` 且 `held_by` 为空。失败后先检查重置结果和会话的 `console.log`。

## 修改场景时的边界

- [场景文件](../configs/scenes/high_shelf_transfer.yaml) 给出支架、货架、台面、水瓶、机器人、工位接近偏移和相机。改变实例位置时同步检查 `workspace.reachable_surfaces` 与实际几何。它是可操作台面清单，控制器还会检查运动是否可达。
- [固定臂控制器](../robot_agents/franka_vlm_agent/robot/adapter.py) 读取仿真物体的包围盒和接触状态。它根据 [Panda URDF](../robot_agents/franka_vlm_agent/robot/motion.py) 求解侧抓位姿，在关节限位内插值后交给 OmniGibson 的位置控制器。夹爪使用 `sticky` 辅助抓取。该方案依赖已标定的侧向通道，移动货架或更换瓶型后需再次检查净空、夹爪宽度和抓取姿态。
- [型号技能](../configs/robot_types/franka/skills.yaml) 和 [Agent 提示词](../robot_agents/franka_vlm_agent/agent/prompts/assigned.md) 决定工具及调用要求。仿真共享同一物理时钟，所有机器人每个 tick 合并执行一步。
- 交接桌的 `placement_radius_m` 限制落点距离中心不超过 4.5 cm。水瓶的 `max_tilt_deg` 限制倾角不超过 12°。中心在不同仿真时刻连续检查三帧，确认松爪、支撑面、低速、低漂移，以及固定臂已回到待机姿态。失败后停止下发，无自动重规划。
