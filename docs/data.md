# 数据说明

## 三档语料与使用边界

| 档位 | 来源 | 计划规模 | 当前状态 | 允许得出的结论 |
| --- | --- | --- | --- | --- |
| A 真实语料 | 合作服务商脱敏工单 | 800–1500 条 | **尚未获得** | 唯一允许支撑效果结论的档位 |
| B 公开语料 | 公开运维事件报告与日志 | 300–500 条 | 未接入 | 只用于验证方法可迁移性 |
| C 合成语料 | 按真实分布手工构造 | 约 500 条 | **已具备 24 + 12 条** | 只用于压力测试与链路验证 |

仓库里现有的全部数据都在 C 档。**任何由它们得出的准确率、提升幅度、误杀率，
都不能作为效果结论**，包括 README 与评估报告里的所有数字。

## 现有数据文件

| 文件 | 内容 | 规模 | 用途 |
| --- | --- | --- | --- |
| `datasets/demo/corpus.jsonl` | 主演示语料 | 24 条工单 | 迁移集、时序集、证伪集的底料 |
| `datasets/demo/corpus_shift.jsonl` | 含一次备件换代的语料 | 12 条工单 | A4 消融（变更触发是否必要） |
| `datasets/demo/dictionary.jsonl` | 实体词典种子 | 19 条 | 实体对齐；故意漏掉一个动作以验证候选实体路径 |
| `datasets/demo/transfer.jsonl` | 经验迁移集 | 12 题 | 一次解决率 |
| `datasets/demo/transfer_shift.jsonl` | 变更后迁移集 | 4 题 | 旧做法残留率 |
| `datasets/demo/temporal_conflict.jsonl` | 时序冲突集 | 6 题 | 当时／现在双问答 |
| `datasets/demo/falsification.jsonl` | 证伪集 | 4 条 | 降权延迟与误杀率 |

计划书要求的三套测试集规模是 200 题 / 50 任务 / 100 条，当前样本量远低于此，
因此报告里的置信区间很宽。样本扩到目标规模前，任何百分比都只能当作"链路通了"的信号。

## A 档接入方式

真实工单不会天然符合管线要求，所以中间加了一层导入器：映射字段、逐行校验、
扫描个人信息，被拒的行写 sidecar 清单，不静默丢弃。

给数据提供方看的是 [export-spec.md](export-spec.md)：字段定义、数量与时序要求、
`raw_text` 写法、脱敏分工、交付前自检清单。那份规范的目标是让导出的文件
一次通过下面的 `--dry-run`，不必来回返工。

```bash
# 1. 按模板整理（JSONL 或 CSV 均可）
#    datasets/schema/atier_template.jsonl

# 2. 先干跑，看完整率与拒收原因
python scripts/import_real.py path/to/tickets.csv --tenant atier --dry-run

# 3. 完整率达到 95% 再入库
python scripts/import_real.py path/to/tickets.csv --tenant atier

# 4. 跑管线与评估，并把档位标成 A
python scripts/run_pipeline.py --tenant atier
python scripts/run_suite.py --tenant atier --tier A
```

必填字段：`ticket_id` `site` `asset_id` `occurred_at` `raw_text` `fault_code` `action` `resolved`。
选填：`asset_model` `batch` `duration_min` `parts`。

`resolved` 必填的原因：留空只能被当成"未闭环"，等于把未知结果记成失败证据。
接受 是/否、已解决/未解决、返修、1/0；多个动作或备件用分号分隔。

## 脱敏方式

合成语料不含真实个人信息，设备编号（`CNC-01`、`SW-01`）、备件号（`seal-kit-x200`）
均为虚构。若后续接入 A 档真实工单，需要遵守：

1. 人员姓名、联系方式、客户名称在导入前替换为编号；
2. 原始文本只进 `event.raw_text`，不进入提示词以外的地方；
3. 删除请求走 `scripts/purge.py`，原文做不可逆替换并记 `redacted_at`。

导入器能自动识别手机号、邮箱、身份证号并拒收该行；**人名与客户名称无法可靠识别**，
必须在导出环节替换掉，这是接入方需要保证的部分。逐项分工见
[export-spec.md 第五节](export-spec.md)（脱敏要求）。

## 许可

仓库内代码与合成数据为本项目自建，可自由用于演示与评审。
第三方基线（Mem0、Graphiti）未引入代码，也未纳入本仓库分发。

## 结论强度对照

| 结论 | 需要的数据档位 | 当前能否成立 |
| --- | --- | --- |
| 系统能区分"当时"与"现在" | C 档即可 | 机制成立，规模不足 |
| 事件触发失效比纯时间衰减有效 | C 档（含变更场景）即可 | 机制成立，规模不足 |
| 一次解决率相对普通 RAG 提升 ≥8pp | A 档 | **不成立**，当前为 +0.0pp |
| 误杀率 ≤10% | A 档真实回填 | **待验证**，当前为公式模拟 |
| 单次召回成本低于基线 | C 档即可 | 成立且差距明显（63 字 vs 338 字） |
