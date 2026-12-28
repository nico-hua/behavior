# 协作场景 04–08 开发与验收记录

更新于 2026-12-28。开发和仿真以 Linux 服务器 `jn-shore-5090` 的 `/home/yousatech/behavior` 为准，Windows 工作区为 `D:\Github Project\behavior`。配置与指令见[场景手册](docs/scenes.md)，原始设计见[协作方案](docs/multi-robot-scenario-designs.md)。

## 仿真记录

| 场景 | Linux 归档根目录 | 顶层任务 ID | 本轮复核结果 |
| --- | --- | --- | --- |
| 04 双车交换 | `records` | `909826d80b594fc684a0abf5b7099e18` | 四次放置、退回和交换通过，底盘最小中心距约 0.729 m，近距制动 0 次 |
| 05 绿牌 | `records/validation_inspection_delivery` | `266c7ea54032412298a70081ac9d34d6` | 读牌并停车后送达 |
| 05 红牌 | 同上 | `e699a828bc814a4fb7ba729ede01d69a` | 拒送，水瓶留在原桌 |
| 05 灰牌 | 同上 | `f2b0ae76b80945f79094e5e14b34c716` | 模拟不可读，拒送，水瓶留在原桌 |
| 06 厨房备餐 | `records` | `3d74e03083ce4ee8857b12485bd023da` | 牛奶和水在对应区域放稳，Fetch 关好滑门 |
| 07 仓储物流 | `records/validation_warehouse_transport` | `52492b4018a3420cb0f22898e1a10d6d` | 装运和卸货通过，运输最大偏心约 1.03 mm，空车返回并制动 |
| 08 协同装箱 | `records` | `eafe1e58c7e4464c8fb71a954c719782` | 三件入箱并双臂送达，箱体及内容物均已释放 |

05 的红牌和灰牌任务应显示 `failed` 且配送节点为 `skipped`，验收结果为 `verified=true`、`outcome=refused`。这些是特定配置下的逐次仿真记录，不代表重复运行成功率。

## 本次修复

- 断线前的 5 个文件均已按原摘要核对并同步。07 从归档取回上次断线后的结果。只读查询在同一帧内返回时可没有运动轨迹，但必须有匹配的成功动作记录。其余动作仍需轨迹。
- 06 增加 Fetch 航向校正、末端位置反馈和分段返程。关门前核对 `milk_ready`、`water_ready`，控制器再次检查两个台面的实物。最初的对位故障见 `6f9ad4f46b104d848827e8182f1fb6fe`。
- 08 修正 R1 躯干高度和 Stretch 的地板越界问题。原任务 `9943b3531fb24fb299bc0a983ea38832` 在取饼干盒时遇到约 57° 的偏转。现按盒子实测朝向转腕，夹住短边后抬起并回正。将放进箱内的 `place_in` 与整箱落台的 `place_container` 分开验收。
- [交接检查](behavior_runtime/coordination.py)负责校验场景完整任务的分工、依赖和放行条件。[放置检查](behavior_runtime/placement.py)核对连续物理帧。各机型按当前工位标定，修改物体或工位后需复测。
- 08 最初 Stretch 起点超出地板。调整后仍在原出货台附近复现了双腕保护停机（`records/validation_collaborative_packing/runs/c39ed668f15a4999aaba711d6aab6d87`）。将出货台中心移到 X=−1.37 m 后，完整任务 7 个节点通过。整箱平移 181 帧，双爪始终夹持且三件商品均在箱内。最终 3 帧箱体中心偏差约 4.1 mm。
- R1 单机测试 `records/validation_r1/sessions/a93259c22b0f4d99bf8d1acc5e23fbc2` 复现了 57.28° 斜放，抓盒和装箱通过。该次使用原布局，后续整箱搬运触发保护停机。此记录仅用于排查，完整验收采用上表的三机任务。

## 验证范围

Linux 的 168 项测试和 9 个场景配置检查全部通过。06、08 使用更新后的代码从自然语言指令开始执行，两场最终验收的工具调用均无失败。04、05、07 复核了已有归档。测试服务已关闭，两张 5090 均已释放。

## 在服务器复核

```bash
cd /home/yousatech/behavior
source /home/yousatech/miniconda3/etc/profile.d/conda.sh
conda activate behavior
git status --short
bash behavior.sh status
python -B -m unittest discover -s tests -t .
for f in configs/scenes/*.yaml; do
  python -B -m behavior_runtime check --scene "$f" || break
done

# 用表中任意一组 ID 和根目录核对已有记录，不会启动仿真
ID=eafe1e58c7e4464c8fb71a954c719782
ROOT_DIR=records
python -B -m tests.verify_cooperation "$ID" --offline --records "$ROOT_DIR"
```

归档根目录下的 `runs/<ID>/` 包含任务图 `planning/dag.json`、操作事件 `events.jsonl`、结果 `result.json` 和可用的 `overview.mp4`。`sessions/<session>/tasks/<task_id>/` 包含 `physical_checks.jsonl` 和 `trajectory.jsonl`。07 的录像可读取，因上次连接中断，完整过程以物理轨迹为准。需要重新提交时先按[场景手册](docs/scenes.md#launch)检查服务和初始布局，避免覆盖正在进行的测试。
