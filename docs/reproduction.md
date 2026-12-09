# 空库复现验证报告

**验证对象**　`python scripts/bootstrap.py`：从空库一条命令完成建表、灌数据、跑管线、出评估报告。

**执行时间**　2026-12-08 22:37（UTC+8）
**报告整理**　2026-12-09
**结论**　通过。七步全部成功，重复执行幂等，四项关键行为在全新数据上符合预期。

> 本报告只验证「能不能复现」与「机制是否按设计工作」。
> 所有百分比仍来自 C 档合成语料与离线规则回答器，**不构成效果结论**。

---

## 一、验证方法

为避免污染开发库 `mmem`，另建独立数据库 `mmem_verify`，只通过环境变量覆盖连接串。
容器沿用 `docker-compose.yml` 的配置，不新建实例。

| 项 | 值 |
| --- | --- |
| 操作系统 | Windows |
| Shell | PowerShell 5 |
| Python | 3.13.13 |
| 数据库 | PostgreSQL 16 + pgvector（镜像 `pgvector/pgvector:pg16`） |
| 连接端口 | 宿主 5433（本机 5432 被系统 PostgreSQL 占用） |
| 临时库 | `mmem_verify`（验证后已删除） |

```powershell
docker exec mmem-db psql -U mmem -d mmem -c "create database mmem_verify"
$env:DATABASE_URL="postgresql://mmem:mmem@localhost:5433/mmem_verify"
python scripts/bootstrap.py --skip-docker
```

`--skip-docker` 表示容器已在运行，其余六步照常执行；脚本内部调用 `apply_schema()`
时读取同一个环境变量，因此整条链路都落在临时库上。

---

## 二、首次运行：七步结果

| 步骤 | 实际输出 | 判读 |
| --- | --- | --- |
| 1 启动数据库 | `pgvector 已就绪` | 跳过 docker compose，连接检查通过 |
| 2 应用 schema | `表已就绪` | 六个迁移文件按序执行成功 |
| 3 导入语料 | `事件 24 条，新增切片 24 条` | 与 `corpus.jsonl` 行数一致 |
| 4 灌实体词典 | `新增实体 19 条` | 与 `dictionary.jsonl` 行数一致 |
| 5 重建记忆 | `判定 {'new': 9, 'supersede': 3, 'update': 11, 'dispute': 1}` | 24 条事件全部产出判定 |
| 6 变更检测 | `疑似变更点 0 个，置失效经验 0 条` | demo 主语料无工程变更，符合预期 |
| 7 全量评估 | `完成，用时 5.5s，报告见 reports/evaluation.md` | 三套测试集 + 五组消融合成报告 |

**库内终态**

| 表 | 行数 | 说明 |
| --- | --- | --- |
| `event` | 24 | 原始事件，与语料一致 |
| `doc_chunk` | 24 | 一条工单一个切片 |
| `entity` | 20 | 19 条词典种子 + 1 条运行时候选实体 |
| `experience` | 12 | 重建后的经验行数，含已被取代的历史版本 |
| `experience_outcome` | 24 | 每条事件一条结果证据 |

**报告头部核对**（`reports/evaluation.md`）

- 语料档位：C 档，共 24 条工单
- 回答器：`rule`；向量化：`HashingEmbedder`（dim=1024）
- 题量：迁移集 12、时序集 6、证伪集 4
- 警告语存在，明确写了「不得作为效果结论」
- 主结果表三行齐全：B0 58.3%、B1 83.3%、本系统 83.3%

第 6 步命中 0 个变更点是预期行为：`corpus.jsonl` 不含工程变更场景，
变更触发能力由 A4 消融（`corpus_shift.jsonl`，旧做法残留率对照）覆盖，
不属于本次复现的验证范围。

---

## 三、幂等性

在同一库上再跑一次 `bootstrap.py`：

```
[3/7] 导入语料    事件 24 条，新增切片 0 条
[4/7] 灌实体词典  新增实体 0 条
[5/7] 重建记忆    判定 {'new': 9, 'supersede': 3, 'update': 11, 'dispute': 1}
[7/7] 全量评估    完成，用时 5.4s
```

切片与实体均无新增，判定结果与首次完全一致。说明四处幂等设计都成立：
事件幂等键、切片 `uuid5` 主键、词典 `on conflict do nothing`、
派生层清空后按同一批事件重建。

---

## 四、干净库上的行为抽检

### 1. 站点隔离

```bash
python scripts/search.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042
python scripts/search.py --site S1 --asset-model X-300 --batch B2025Q1 --fault-code E1042
```

S2 返回 1 条候选（`clean-valve-screen`，评分 0.699，匹配 100%，置信 0.60，
时效 0.37），并附「存在争议：1 条候选另有相反记录」的提示；
S1 同一条件返回「没有符合条件的经验」。站点隔离按预期生效。

### 2. 双时间问答

```bash
python scripts/ask.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042 \
    --as-of 2025-03-01T00:00:00+08:00
python scripts/ask.py --site S2 --asset-model X-300 --batch B2025Q1 --fault-code E1042 \
    --as-of 2025-05-01T00:00:00+08:00
```

| 问的时间点 | 答案 | 当前状态 |
| --- | --- | --- |
| 2025-03-01 | `replace-seal-kit`，有效 2025-02-08 → 2025-04-21 | 已被取代 |
| 2025-05-01 | `clean-valve-screen`，自 2025-04-21 起有效 | 争议中 |

被取代的经验在历史区间内仍能答出，说明查询只看有效区间、不看当前状态。

### 3. 删除链路

```bash
python scripts/purge.py --self-test
```

- 先用错误站点删除：`拒绝：ScopeViolation`，越界被拦截
- 换正确站点：冲突对 0 行、结果证据 1 行、经验 1 行、候选匹配 0 行、
  抽取结果 1 行、检索切片 0 行、人工队列 0 行、事件脱敏 1 行，合计 4 行
- 残留派生行 0（应为 0）

### 4. 服务经理报表

```bash
python scripts/report.py summary --site S1
```

```
事件 13 条
经验 7 条：在效 6 / 争议 0 / 已取代 1 / 变更失效 0 / 已撤回 0
证据 13 条：闭环 12 / 未闭环 1 / 返修 0
置信度：≥ 0.65 3 条　< 0.65 3 条（只统计在效与争议）
```

与开发库 `mmem` 上的输出逐项一致，说明报表读的是数据本身，不依赖任何本地缓存。

---

## 五、结论与边界

**本次可以成立的结论**

1. 空库到评估报告，一条命令可复现，七步无人工干预。
2. 重复执行不重复写入，派生结论可被清空重建。
3. 站点隔离、双时间、删除链路、报表四处在全新数据上行为一致。

**本次不能证明的事**

- 任何效果数字。语料是 C 档合成样例，回答器是离线规则替身；
  `reports/evaluation.md` 头部已强制标注这一点。
- A 档真实语料下的表现——数据尚未获得，导入通道与导出规范已就绪。
- B2（Mem0）／B3（Graphiti）基线的对比——需独立运行时，报告里列为未运行。
- `pass^5` 稳定性——回答器确定性，重复运行恒等，须接真实模型后才有意义。

---

## 六、清理

- 临时库 `mmem_verify` 已删除。
- 应用侧读写全部指向临时库；建库与删库通过容器内的 `psql` 以 `mmem` 为维护库执行，
  未改动开发库的任何数据。
- `reports/evaluation.md` 为本次运行重新生成，口径与内容结构不变（生成时间会变）。
