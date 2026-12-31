# 中心规划器

[中心 API](../behavior_runtime/api.py)、[调度器](scheduler.py)和机器人 Agent 在同一进程内运行。仿真通过本机接口提供当前状态并执行技能。当前方法标识为 A，不加载历史任务、示范图或跨任务记忆。

## 规划协议

[中心提示词](prompts/system.md) 要求规划器只返回 `tasks`。每项代表一台机器人可以连续完成的子任务，具体动作与工具由机器人自行选择。节点仅有四个字段。

| 字段 | 用途 |
| --- | --- |
| `id` | 图内唯一的子任务标识 |
| `robot_id` | 执行子任务的机器人实例 ID |
| `description` | 自然语言子任务目标和限制。提示词要求每次提到物体时都附上场景 ID |
| `depends_on` | 直接前驱 ID 数组。没有依赖时用空数组 |

例如，对单机场景的一次观察任务，模型可以给出以下输出。示例仅用于说明数据格式。

```json
{
  "tasks": [
    {
      "id": "inspect",
      "robot_id": "robot_1",
      "description": "确认蓝桌（blue_table）上的易拉罐（can）是否直立。",
      "depends_on": []
    }
  ]
}
```

## 一条指令的生命周期

1. [SceneCatalog.context](../behavior_runtime/config.py) 向中心提供当前场景、物体 ID、名称、空间关系、机器人状态及技能。首轮用户消息包含 `scene`、`robots`、`robot_types` 和 `instruction`。修订时可增加本次任务的 `current_run`。
2. [Planner.generate](planner.py) 通过记录回调保存模型回复，校验[图结构](models.py)与执行者。提示词要求按 `名称（ID）` 引用场景实体。[运行时](../behavior_runtime/planning.py) 按场景原名和显式 ID 做字面匹配，兼容英文括号。漏标、裸 ID、名称与 ID 错配或引用未知 ID 只产生警告，原文照常派发，不触发重规划。该检查无法识别所有别称或代词。
3. [调度器](scheduler.py) 按依赖和机器人空闲状态派发。不同实例可并行，同一实例串行。每次派单分配新的 `task_id`。机器人收到的第一条用户消息只有任务描述和直接前驱摘要。节点不传场景快照或预定动作。用于仿真动作追踪的会话和任务编号仍由运行时维护。
4. [机器人 Agent](../robot_agent/worker.py) 依据本机技能、观测和反馈决定操作。仿真在动作执行时检查工具参数、物体持有、工位占用和工作区。条件型任务依赖描述和前驱报告，调度器仅按 DAG 依赖调度。
5. 调度器收到有效成功报告后释放后继节点。失败后停止派发并通知并发节点退出。默认不重规划，配置预算后才可修订被拒草稿或在确认失败后规划剩余工作。证据不足为 `unconfirmed`，动作状态未知为 `unknown`，后者会隔离会话。检查实际物体状态时可查[任务终态快照](../docs/scenes.md#snapshot)。

## 追溯与验证

```bash
python -B -m unittest tests.test_autonomy tests.test_projection tests.test_planning tests.test_runtime
RUN=records/runs/$ID
jq '{method,plans,plan_version,budget,recoveries,timing,model_usage}' "$RUN/result.json"
jq -r '.messages[0].content' "$RUN/planning/attempt_000/prompt.json"
jq '.messages[1].content | fromjson' "$RUN/planning/attempt_000/prompt.json"
```

如发现物体标注问题，可查看任务详情的 `plans[].warnings` 和对应的 `planning/attempt_NNN/validation.json`。带警告的有效计划仍为 `ok: true`。警告只供追溯，不写进 DAG、机器人消息或下一轮提示词。

每个 `attempt_NNN/` 保留提案对应的快照、投影、请求、脱敏回复、可解析的草稿、校验与通过后的计划。首轮仍可从 `planning/prompt.json` 等原路径读取。首个通过校验的版本是 `G0.json`，后续依次为 `G1.json` 等。规划失败的提案保留在尝试目录。只规划不会产生派发时刻。查看[接口用法](../docs/api.md)与[场景手册](../docs/scenes.md)。
