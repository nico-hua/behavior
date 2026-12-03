# 修改 Stretch 场景

所有路径均相对于服务器上的 `/home/yousatech/behavior/stretch_vlm_agent`。当前启动布局为蓝桌上一个易拉罐（`can`），棕桌上一瓶水（`water_bottle`），另有固定的 `trash_bin`。导航工位只有蓝桌、棕桌和垃圾桶。两件桌上物品都能抓取和放置。下表按你想改变的行为列出修改入口。

## 按变更类型查文件

| 想改什么 | 必改 | 何时还要改 |
| --- | --- | --- |
| 在同一桌面内挪动物品、调整大小、外观或更换同类模型 | `robot/scene.json` 中对应的 `objects[]` | 若对外报告的颜色、类别也变化，更新 `robot/scene_observation.py`。桌面布置和抓取净空变化时调整相应测试与文档。 |
| 改变一个可抓物的起始支撑桌 | `robot/scene.json` 的位姿和 `robot/props.py` 的 `INITIAL_TABLES` | 若移动的是原罐子，复核下文中的蓝桌、棕桌兼容检查。若桌名变化，还需同步固定设施、工具、旧名称映射和文档。 |
| 增加一个只供相机观察的物体 | `robot/scene.json` | 它加载后会出现在 `GET /scene/objects` 的非机器人清单中，`skill_target` 为 `false`。需要颜色或友好类别时补充观测映射。把有碰撞体的装饰放在操作区时，还要检查放置避让和导航。 |
| 增加一个桌上可抓物 | `robot/scene.json`、`robot/props.py` 中的 `INITIAL_TABLES`、`agent/tools.py` 中的 `GRASPABLE`、`agent/prompts/system.md` | 选择现有支撑桌时，适配器注册、重置测量和逐物品日志会使用映射中的新 ID。若要公开颜色标签，更新观测映射；若需要新抓法，修改 `robot/adapter.py`。补上对应测试和用例文档。 |
| 增加一张可放置的桌，或一个可投放的容器 | `robot/scene.json`、`robot/props.py` 中的固定设施清单（导航工位由 `NAVIGATION_STATIONS` 注册）、`agent/tools.py` 中的 `SURFACE` 或 `CONTAINER`、`agent/prompts/system.md` | 新台面需要出现在逐物品支撑日志时，检查 `robot/serve.py` 的桌清单来源。新容器需要独立记录“已放入”时扩展该文件的容器测量。目标的接近方向、开口或表面几何变化时复核适配器。 |
| 改名、删除技能目标或更换整个房间 | 按上表的对象角色移除或替换相应配置、注册和模型工具 ID | 全文搜索旧 ID，检查重置断言、轨迹兼容字段、导航工位、相机视角、`robot/serve.py` 的场景名、测试与文档。如果保留旧桌名作为输入，在 `robot/props.py` 的 `TABLE_ALIASES` 中维护对应关系。 |

### 模型、摆位与机器人技能

- `robot/scene.json` 中的 `name` 是场景 ID。两张桌子是 `PrimitiveObject`，可用 `scale` 调整尺寸、用 `rgba` 设置颜色。水瓶是 `DatasetObject`，由 `category` 和 `model` 选择服务器上的模型。用米设置位置及尺寸。对数据集模型，用启动后的实际包围盒核对底面和桌面高度。
- `robot/adapter.py` 的 `navigate` 为已有工位选取北侧接近点。当前场景配置中 `trav_map_with_objects` 为 `false`。挪桌或增加大件家具后，要实际走通路线并确认机械臂能从停车点伸到目标。
- `pick` 对准物体包围盒的水平中心。对低矮物体，`robot/props.py` 的 `grasp_height` 会抬高侧向接近的位置，给腕部和桌沿留出间隙。换成高瘦瓶、带把手的杯或不规则物品时，应验证夹爪能接触正确部位，抬起、收臂后物品仍在夹爪中。`place_on` 通过 `robot/props.py` 的 `table_drop_point`，沿当前伸缩方向寻找桌面内的空位；已注册的其他桌上物品参与避让。若要把装饰品也作为障碍物，需扩展适配器传给该函数的包围盒清单。`place_in` 要求容器模型带 `fillable` 或 `openfillable` 元链接，且实际开口容得下持有物。
- 调整导航范围时要更新 `robot/props.py` 中的 `NAVIGATION_STATIONS`，并核对 HTTP 和 Agent 的 `navigate.target` 枚举。桌上新增可抓物时，更新抓取参数即可。`agent/prompts/system.md` 提供 ID 和用途，当前摆放由模型通过 HEAD、WRIST 观察。沿用 `navigate`、`pick`、`place_on`、`place_in` 的现有请求结构时，HTTP 路由可以复用。

### 观测、快照与兼容字段

`robot/scene_observation.py` 的 `read_geometry` 遍历场景注册表，`_NAMED_GEOMETRY` 覆盖部分物体的类别与颜色标签。几何体视觉上的红色来自场景配置，HTTP 返回的 `color: "red"` 来自该映射。`robot/camera_observation.py` 将 HEAD 映射到 `eyes`，WRIST 映射到 `eef_link`。挪物品后可先用 `look` 转头取景；更换机器人或相机挂载时再检查此文件以及 `robot/scene.json` 的 `robots[].sensor_config`。WebRTC 全景视角单独由 `robot/serve.py` 的 `frame_camera` 设置。

启动时，`robot/serve.py` 读取 `robot/scene.json`，推进仿真预热，再调用 `SceneReset.capture` 保存本次会话的快照。`POST /reset` 将本次快照载回同一仿真，推进物理后检查桌面支撑、位姿、速度和机器人状态。修改磁盘上的场景配置要重新启动仿真，新进程才能建立新的初始快照。

`robot/reset_scene.py` 的常规支撑关系由 `INITIAL_TABLES` 生成。现有兼容字段单独引用了 `can_on_blue_table`、`trash_bin` 和 `brown_table`，并检查原罐在蓝桌上、在垃圾桶外、离开棕桌。改变这些初始关系或移除相关 ID 时，要同步调整 `robot/reset_scene.py` 中的查询、断言和对应测试，否则可能在预热时读不到旧键或校验失败。

`robot/serve.py` 在 `runtime/latest/physical_checks.jsonl` 的每次动作前后记录 `objects.<物体ID>` 的 `position_m`、`held`、`inside_trash_bin` 和 `on_tables`。当前桌清单取自 `INITIAL_TABLES` 的值，容器指标固定指向 `trash_bin`。`before` 和 `after` 中保留的旧字段 `can_xyz`、`holding_can`、`inside_bin`、`on_target_table` 仍指原罐；修改目标或字段时还要考虑已有轨迹的读者。

## 重载与验收

以下命令在服务器 Bash 中执行，示例使用 `jq`。先检查 JSON 并运行回归测试。相关用例包括 `test/test_scene_observation.py`、`test/test_prop_skills.py`、`test/test_reset_scene.py`、`test/test_agent_tools.py` 及 `test/test_agent_prompt.py`。对外可用目标和示例变化时，同步更新项目 README、`docs/API.md` 和 `docs/AGENT_GUIDE.md`。

```bash
cd /home/yousatech/behavior/stretch_vlm_agent
/home/yousatech/miniconda3/envs/behavior/bin/python -m json.tool robot/scene.json >/dev/null &&
  /home/yousatech/miniconda3/envs/behavior/bin/python -B -m unittest discover -s test -t . -v
```

改动机器人或场景时，在没有活动任务、机器人空闲的时段重新加载。这个操作会结束旧仿真会话，WebRTC 客户端需要重新连接。以下代码等待旧进程退出后再启动。若同时改了 Agent 提示词或工具，再执行 `AGENT_PYTHON=/home/yousatech/miniconda3/envs/behavior/bin/python ./agent_service.sh restart`。

```bash
cd /home/yousatech/behavior/stretch_vlm_agent
(
  set -e
  api=http://127.0.0.1:18765
  curl --noproxy '*' -fsS "$api/agent/health" | jq -e '.busy == false' >/dev/null
  curl --noproxy '*' -fsS "$api/status" | jq -e '.busy == false' >/dev/null
  ./service.sh stop
  for i in {1..90}; do
    ./service.sh status >/dev/null 2>&1 || break
    sleep 1
  done
  if ./service.sh status >/dev/null 2>&1; then echo '旧仿真仍在退出中' >&2; exit 1; fi
  flock -w 30 runtime/gpu-1.lock true || { echo 'GPU 1 仍在使用，请稍后启动' >&2; exit 1; }
  ./service.sh start
)
```

若仿真服务尚未启动，直接在项目根目录执行 `./service.sh start`。场景加载需要时间，重复执行第一条查询，直到返回 `ready: true`，再查技能目标和双摄视野。

```bash
curl --noproxy '*' -fsS http://127.0.0.1:18765/health | jq '{ok,ready}'
curl --noproxy '*' -fsS http://127.0.0.1:18765/scene/objects |
  jq '[.objects[] | select(.skill_target) | {id,category,color,position_m,aabb_m}]'
curl --noproxy '*' -fsS http://127.0.0.1:18765/cameras/head -o /tmp/stretch-scene-head.jpg
curl --noproxy '*' -fsS http://127.0.0.1:18765/cameras/wrist -o /tmp/stretch-scene-wrist.jpg
```

检查物体底部与预期桌面高度、物品间距和画面遮挡。随后用一个目标走完导航、抓取、搬运和放置，等待每个动作终态，再对照 `held`、`on_tables` 或 `inside_trash_bin` 确认释放位置和其他物品的状态。如果后续在同一张桌面放置多件物品，应为张开的夹爪留出间隙。用动作前后的 `position_m` 检查邻近物品是否滑动，即使 `on_tables` 显示它仍在桌上。可直接采用接口手册的水瓶入桶示例。[手动技能及任务命令](API.md)

```bash
cd /home/yousatech/behavior/stretch_vlm_agent
tail -n 1 runtime/latest/physical_checks.jsonl | jq '{request,before:.before.objects,after:.after.objects}'
```

最后，在当前任务结束后运行一次重置。下例提交请求并等待终态；检查 `success` 和 `failed_checks`，再读一次场景接口确认实际摆位。

```bash
(
  set -e
  set -o pipefail
  api=http://127.0.0.1:18765
  id=$(curl --noproxy '*' -fsS -X POST "$api/reset" | jq -er '.id')
  while true; do
    result=$(curl --noproxy '*' -fsS "$api/actions/$id")
    case "$(jq -er '.status' <<< "$result")" in
      queued|running) sleep 1 ;;
      *) jq '{status,error,success:.result.restoration.success,failed_checks:.result.restoration.failed_checks}' <<< "$result"; break ;;
    esac
  done
)
```
