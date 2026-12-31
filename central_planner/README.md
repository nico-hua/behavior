# 中心规划器

通过仓库根目录的 [behavior.sh](../behavior.sh) 启动服务。中心规划器、调度器和机器人 Agent 都运行在 [behavior_runtime](../behavior_runtime/__main__.py) 控制进程中。仿真在单独的进程中运行。

## 规划与执行

1. [中心 API](../behavior_runtime/api.py) 接收 `POST /tasks`。运行时取得当前仿真快照，[SceneCatalog.context](../behavior_runtime/config.py) 整理场景、物体关系、机器人工作空间、实时状态和型号技能。
2. [Planner.generate](planner.py) 每次调用都读取 [prompts/system.md](prompts/system.md) 作为系统消息。用户消息是包含 `scene`、`robots`、`robot_types` 和 `instruction` 的 JSON 字符串。仅修改提示词正文时，下一次规划就会读取新内容。场景配置、型号配置和根目录 `.env` 在启动时加载。
3. [Plan](models.py) 校验节点 ID、依赖和环路，并通过 `validate_for` 核对机器人 ID。运行时还会校验[放置目标](../behavior_runtime/placement.py)和[场景交接条件](../behavior_runtime/coordination.py)。配置了 `checkpoints` 的场景要求计划覆盖所有检查点。只规划时到此结束。
4. [execute](scheduler.py) 根据依赖并行调度空闲的不同机器人，同一实例串行执行。每次下发带独立的 `task_id` 和直接前置节点的结果摘要。节点失败时停止下发并请求取消其他执行中的节点，不自动重规划。

每个节点包含 `id`、`robot_id`、`description` 和 `depends_on`。放到台面的任务可声明 `placement`，给出 `object` 与 `target`。参见[任务图示例](../README.md#调度和追溯)。

## 验证和追溯

在仓库根目录使用 `behavior` 环境执行离线测试。

```bash
python -B -m unittest tests.test_planning tests.test_model_requests tests.test_runtime
```

服务启动后，通过[控制台](../docs/web-console.md)或[中心 API](../docs/api.md)提交任务。传入 `plan_only: true` 可以检查模型生成的 DAG，机器人不会执行动作。

默认记录位于 `records/runs/<任务ID>/planning/`。其中 `prompt.json` 保存模型请求，`model_response.json` 保存模型回复，`validation.json` 保存校验结果，校验通过后写入 `dag.json`。在该目录中可用以下命令展开两条消息。

```bash
jq -r '.messages[0].content' prompt.json
jq '.messages[1].content | fromjson' prompt.json
```
