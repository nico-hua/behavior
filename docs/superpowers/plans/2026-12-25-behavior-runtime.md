# 多机器人场景运行时实施计划

按本次对话确认的重构设计，用户通过 18080 端口提交和查询自然语言任务。单控制进程运行调度器和每台机器人的独立 VLM 工作线程，独立仿真进程在主线程对所有机器人联合步进，保留原生 Isaac Sim WebRTC。使用 behavior 环境的 Python 3.11、Pydantic 2、PyYAML、httpx、FastAPI、SQLite 和 OmniGibson 3.9.1。

## 全局约束和复核重点

场景 YAML 为实例清单，型号文件声明控制器和工具，默认保持旧版单机入口可用。仅一次中心规划，失败终止，不自动重发。特别检查配置与运行场景不匹配、同机器人多个就绪节点、错误或迟到的任务上报、双机联合步进和取消、异常中断后的归档与恢复。

## 可独立验收的改动

- [x] 在 tests/test_scene.py 验证单机配置与原配置等效、双机角色和错误引用。运行 python -m unittest tests.test_scene 确认新增场景加载前失败。用 behavior_runtime/config.py 的 load_scene(path) 校验 configs/scenes 和 configs/robot_types 并输出 og_config()，以相同命令验证。
- [x] 在 tests/test_planning.py 检查简化图、并发、失败联停和同机等待。先确认新接口缺失，再实现 central_planner/planner.py 的 Planner.generate 和 central_planner/scheduler.py 的 execute，复跑验证。
- [x] 在 tests/test_stretch_worker.py 先检查上报、错报和取消。实现 behavior_runtime/worker.py 的 StretchWorker.run 及动态技能解析，复跑验证。
- [x] 用无 GPU 的假控制器测联合步进、按机器人隔离与停止，再实现 behavior_runtime/simulation.py 及 robot_agents/stretch_vlm_agent/robot 控制改造。用单机与双机分别验证物理动作、WebRTC、重置。
- [x] 在 tests/test_runtime.py 先测试健康、提交、查询、取消、重启和异常。实现 behavior_runtime 的存储、控制生命周期、API 和 CLI，验证控制进程与仿真的配置摘要和会话一致。默认 API 为 127.0.0.1 端口 18080。
- [x] 在服务器运行 python -m unittest discover -s tests -t . 及既有回归用例。记录实测结果、已知限制和运行命令，检查 git diff --check。未经另行要求不提交或推送。

## 验收结果

启动和复测命令见[仓库说明](../../../README.md)。在 Linux 的 behavior 环境中，39 项运行时测试和 136 项 Stretch 测试通过。原中心规划器的 35 项测试在 Windows 上通过。脚本停止测试确认中心端口、内部端口和 GPU 锁均释放。保留原 CRLF 文件时用 `git -c core.whitespace=cr-at-eol diff --check` 检查。

单机和双机都用本地脚本模型调用真实控制逻辑与 GPU 仿真，验证转头、上报、汇合、失败停派和重置。双机验收会话为 `ae027de97b0d49c8839680ef8f8dc9cb`。在该会话的 `tasks` 目录下可按轨迹的 tick 和 robot_id 复核以下操作。

| 仿真步骤 | 验证结果 |
|---|---|
| 69–132 | 两个并发节点各保存 64 条转头轨迹，汇合节点收齐两份动作摘要 |
| 151–318 | 直接调用物理技能，两台机器人分别导航到蓝桌和棕桌 |
| 334–416 | 两机并发抓取，实时状态确认易拉罐和水瓶分别由对应机器人夹持 |
| 602–845 | 易拉罐回到蓝桌，水瓶移至垃圾桶内，检查 OnTop 和 Inside 关系后重置成功 |

已检查全景渲染帧、两台机器人的头部和腕部相机、WebRTC 扩展、工作站到 TCP 49100 的连接。桌面客户端的 UDP 媒体播放以及在线大模型的规划与视觉判断尚未验证。
