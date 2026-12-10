# 设备维保经验记忆系统

> 别人做记忆的存与取，本项目做记忆的过期与证伪：让系统能说出"这条经验现在还该不该信"，
> 而不只是"以前有没有类似的事"。

当前进度：**交付就绪（W12）**。一条命令可从空库复现全流程并产出评估报告；
决策记录与数据说明见 `docs/`。
报告里的数字目前全部来自合成语料与离线替身，**不能作为效果结论**。

## 这条链路现在能做什么

1. 工单导入为**不可变事件**（数据库触发器强制只追加，改内容直接报错、物理删除直接拒绝）。
2. 事件派生检索切片，切片带型号／批次／故障码，供基线使用。
3. **写入管线**三步：抽取（Schema 校验 + 注入剥离）→ 对齐（实体词典）→ 候选检索（只找回更早的工单）。
   三类失败各有去处：抽不出来落人工队列、词典未命中建候选实体、召回为空标"无历史对照"。
4. **冲突判定与双时间**：新增／更新／取代／争议四类判定，取代写 `valid_to` 与 `superseded_by`，
   争议双方都标记并保留冲突关系；查询按 `as_of` 返回当时在效的版本。
5. **检索与输出契约**：型号与故障码硬过滤、批次软过滤，按
   `0.40M + 0.25C + 0.15R + 0.10E + 0.10S − P` 打分，输出三档候选、
   证据链、冲突提示与人话置信度，高危动作强制人工确认。
6. **治理**：租户／站点两级作用域（越界直接拒绝并审计）、四角色权限矩阵、
   全链路删除（逐级确认行数 + 原文不可逆脱敏）、提示注入剥离与定界、专家裁决争议。
7. **衰减与失效**：置信度按证据时间加权、分类别半衰期、行为断点检测变更并批量置失效。
8. **报表与导出**：服务经理看站点概览（事件／经验／证据／待复核／变更信号计数）与经验明细，
   管理员可把经验明细导出为 CSV／JSONL；导出记审计，且不含工单原文。
9. **评估**：B0/B1/本系统共用同一套题与判分，三套测试集 + 五组消融 + 冻结门槛对照，
   未接入的基线（Mem0 / Graphiti）与做不了的指标（pass^5）显式列为未运行。

## 30 分钟复现

```bash
python -m pip install -e .
python scripts/bootstrap.py        # 起库 → 建表 → 灌数据 → 跑管线 → 出评估报告
```

`bootstrap.py` 会串起七个步骤并打印每步结果，全程约 10 秒（不含镜像拉取）。
跑完看两个地方：

- `reports/evaluation.md` —— 三套测试集、五组消融、冻结门槛对照、未运行项与负面结果
- `python scripts/search.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042`
  —— 三档候选 + 证据链 + 冲突提示

## 架构

```
                        ┌─ 不可变层 ────────────────────────────────┐
  工单 JSONL ──导入──▶  │ event  只追加；改内容报错，物理删除拒绝       │
                        └──────────────┬───────────────────────────┘
                                       │ 派生（可随时重放）
              ┌────────────────────────┼────────────────────────┐
              ▼                        ▼                        ▼
   ┌─ 写入管线 ──────────┐   ┌─ 记忆层 ─────────┐   ┌─ 检索层 ──────────┐
   │ 1 抽取（Schema+注入剥离）│   │ experience 双时间  │   │ 硬过滤 型号/故障码 │
   │ 2 对齐（实体词典）    │──▶│   trigger/条件指纹  │──▶│ 软过滤 批次        │
   │ 3 候选检索（只找回更早）│   │   confidence 时间加权│   │ 打分 M/C/R/E/S−P   │
   │ 4 冲突判定 四类       │   │ conflict_pair     │   │ 三档 + 证据链      │
   │ 5 落库（取代链/争议）  │   │ change_signal     │   │ 冲突显式提示       │
   └──────────────────────┘   └───────────────────┘   └───────────────────┘
              │                        │                        │
              └──────────┬─────────────┴────────────┬───────────┘
                         ▼                          ▼
              ┌─ 治理层 ─────────────┐   ┌─ 评估层 ────────────────────┐
              │ 租户/站点作用域       │   │ B0 全上下文 / B1 RAG / 本系统 │
              │ 四角色权限矩阵        │   │ 迁移集 · 时序集 · 证伪集      │
              │ 删除链路 + 脱敏       │   │ 五组消融 + 冻结门槛 + 负面结果 │
              │ 审计（含越权与跨域）   │   └────────────────────────────┘
              └──────────────────────┘
```

关键决策与代价见 [docs/decisions.md](docs/decisions.md)，数据档位与结论边界见
[docs/data.md](docs/data.md)，向数据提供方索要的工单格式见
[docs/export-spec.md](docs/export-spec.md)，空库复现的验证记录见
[docs/reproduction.md](docs/reproduction.md)。

## 快速开始（分步）

```bash
python -m pip install -e .                # 装依赖
python scripts/init_db.py                 # 应用 schema
python scripts/load_corpus.py             # 导入 demo 语料
python scripts/seed_dictionary.py         # 灌实体词典
python scripts/run_pipeline.py            # 抽取 → 对齐 → 候选 → 冲突判定
python scripts/detect_changes.py          # 行为断点检测 + 批量置失效
python scripts/search.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042
                                          # 检索：三档候选 + 证据链
python scripts/ask.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042 \
    --as-of 2025-05-01T00:00:00+08:00     # 问"当时该用哪个做法"
python scripts/report.py summary --site S1 # 站点概览（服务经理视角）
python scripts/report.py export --site S1 --out reports/experiences_S1.csv
                                          # 导出经验明细（需 --role admin）
python scripts/eval_top3.py               # Top-3 可用率
python scripts/run_ablation.py            # A3 / A4 消融
python scripts/calibrate_decay.py         # 半衰期校准（只给建议，不自动改）
python scripts/purge.py --self-test       # 删除链路端到端验证（含跨站点拒绝）
python scripts/run_suite.py               # 全量评估：三套测试集 + 五组消融 → reports/evaluation.md
python scripts/run_eval.py --baselines B0,B1   # 仅跑基线
```

改了抽取或判定规则后，用 `python scripts/reset_memory.py` 清空派生层再重跑：
原始事件不动，结论重算。

不装包直接跑也行（仓库根目录即可导入 `mmem`）：

```bash
python -m pip install "psycopg[binary]" pgvector python-dotenv httpx pytest fastapi uvicorn
```

## 可选：本地 Web 界面

不装前端工具链，一个进程起三个只读页面：

```bash
python scripts/serve.py        # http://127.0.0.1:8000
```

检索、双时间问答、站点报表。角色下拉会按标签页自动切换（检索/问答用 engineer，
报表用 manager），越权仍由后端拒绝；页面不提供写入或删除入口。

页面没有登录：角色、租户、站点都由请求方声明，只适合本机演示。默认只绑定
`127.0.0.1`，绑定非回环地址必须显式加 `--allow-remote`，且应在反向代理层补认证。

## 三分钟演示路径

按这个顺序走，每一步都能看到前面看不到的东西。失败路径不跳过。

```bash
# 1. 一条经验、三档候选、证据链、冲突提示
python scripts/search.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042

# 2. 同一个问题换时间点，答案翻转（双时间）
python scripts/ask.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042 \
    --as-of 2025-03-01T00:00:00+08:00
python scripts/ask.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042 \
    --as-of 2025-05-01T00:00:00+08:00

# 3. 跨站点检索被隔离
python scripts/search.py --site S1 --asset-model X-300 --batch B2025Q1 --fault-code E1042

# 4. 删除链路逐级清理，越界删除被拒绝
python scripts/purge.py --self-test

# 5. 变更触发失效的对照：去掉它，旧做法又回来了
python scripts/run_ablation.py
```

演示视频尚未录制。录制时应包含第 3 步的拒绝与第 5 步的残留，这两处是本项目
与"又一个 RAG 应用"的差别所在。

## 目录

```
db/init/001_schema.sql     事件表与不可变触发器、切片表、墓碑、审计
db/init/002_pipeline.sql   实体词典、抽取结果、候选匹配、人工队列、轨迹
db/init/003_memory.sql     经验、结果证据、冲突对
schemas/extraction.schema.json  抽取输出的 JSON Schema（可求值条件的契约）
mmem/ingest/events.py      事件追加（幂等）、删除链路、审计
mmem/ingest/corpus.py      JSONL → 事件 + 切片
mmem/pipeline/conditions.py    可求值条件 DSL
mmem/pipeline/extract.py       抽取 + Schema 校验
mmem/pipeline/align.py         实体对齐与候选实体
mmem/pipeline/candidates.py    候选检索（只找回更早的工单）
mmem/pipeline/runner.py        三步串联、兜底与轨迹
mmem/memory/overlap.py         条件交叠判定与条件指纹
mmem/memory/conflict.py        新增/更新/取代/争议判定
mmem/memory/confidence.py      带先验的加权成功比例（时间加权 / 等权）
mmem/memory/decay.py           半衰期参数与校准
mmem/memory/change.py          行为断点检测与批量失效
mmem/memory/write.py           双时间写入、取代链、争议标记
mmem/memory/temporal.py        as_of 时序查询
mmem/retrieval/scoring.py      六项打分与半衰期
mmem/retrieval/contract.py     分档规则、人话置信度、确认要求
mmem/retrieval/service.py      硬过滤 → 评分 → 分档输出
mmem/reports/service.py        站点概览与经验明细导出
mmem/api/app.py               最小 Web API（检索 / 问答 / 报表）
mmem/api/static/index.html    单页前端
mmem/governance/authz.py       角色权限矩阵与租户/站点作用域
mmem/governance/deletion.py    全链路删除与不可逆脱敏
mmem/governance/injection.py   提示注入剥离与定界
mmem/governance/arbitration.py 专家裁决争议
mmem/eval/datasets.py      三套测试集的格式与校验
mmem/eval/readers.py       回答器（rule 离线 / openai）
mmem/eval/metrics.py       指标口径与门槛常量
mmem/eval/harness.py       基线评测编排与报告
mmem/eval/systems.py       被测系统：B0 / B1 / 本系统
mmem/eval/suites.py        三套测试集的 runner
mmem/eval/report.py        全量评估报告渲染
mmem/baselines/            B0 / B1
datasets/demo/             合成样例语料、词典与测试集
reports/                   评测输出（已 gitignore）
```

## 数据口径：现在跑出来的数字不能用

`datasets/demo` 是**合成样例**，`--reader rule` 是**离线规则替身**。
两者一起用只能验证链路是否跑通，报告头部会强制打出这条警告。

有效数字的成立条件（缺一不可）：

- 语料换成 A 档脱敏真实工单（主结论只能建立在这一档上）；
- `--reader openai` 指向固定的回答模型版本，并写进报告；
- 门槛在第 4 周预实验后冻结入库，冻结后不再调整。

## 三套测试集

| 测试集 | 测什么 | 状态 |
| --- | --- | --- |
| `transfer.jsonl` | 一次解决率是否提升，pass@1 与 pass^k 是否稳定 | 可跑 |
| `temporal_conflict.jsonl` | 问"现在"应答新结论，问"当时"应答旧结论 | 格式已定，待双时间机制（W7） |
| `falsification.jsonl` | 多少次反向反馈后降权，误杀率多少 | 格式已定，待经验层（W10） |

## 关键设计约束

- **事件不可变**：`event` 表的内容列由触发器锁死；派生逻辑改了就用原始事件重跑，不必相信旧结论。
- **双时间**：`occurred_at`（事实在世界中成立）与 `recorded_at`（系统记录到它）分开存，混用会让时序评测直接失效。
- **删除走墓碑**：原始事件不物理删除，删除请求写 `tombstone` 并级联清理派生数据，每级结果入库可核对。

## 还没做

- **A 档真实语料**：导入通道已就绪（`scripts/import_real.py`，含字段校验与 PII 扫描），
  但**数据本身尚未获得**，仓库里没有任何真实工单。效果结论仍不成立，见 [docs/data.md](docs/data.md)。
  需要合作方导出时，把 [docs/export-spec.md](docs/export-spec.md) 发过去，按那份规范交付的文件
  可直接通过 `--dry-run` 自检。
- **B2 / B3 基线**：Mem0 与 Graphiti 需独立运行时，未接入；评估报告里列为未运行。
- **演示视频**：路径已写在上面「三分钟演示路径」，尚未录制。

已知限制一：trigger 只由型号／批次／故障码构成，同一故障码下不同根因的做法只能作为并行方案共存。
已知限制二：变更检测是行为断点近似，操作员换人也会误报，所以命中的经验只置失效、进待复核，不直接删除。
已知限制三：证伪集是公式级模拟，两类反馈序列由人工指定；真实场景的失败分布更复杂，
误杀率可能被低估，须以 A 档数据的真实回填验证。
