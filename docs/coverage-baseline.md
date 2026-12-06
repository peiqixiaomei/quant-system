# 覆盖率基线 & 工程化存量清单（T17 / B8）

> 生成日期：2026-12-05；重测日期：2026-12-06（item 91 覆盖率补齐后）。
> **本文件只记录基线，不设门槛**（`fail_under = 0`）。
> 后续任何 PR 不应让以下数字显著下降。

## 1. 运行环境与命令

```bash
pip install -e ".[dev]"
python -m pytest tests --cov --cov-report=term-missing
```

- 测量环境：CI（Linux，Python 3.11 / 3.12）。item 91 的数字取自 CI 的 coverage
  输出，见第 7 节；本机 Windows 3.14 上 `backend/app/db.py` 覆盖率略低（49% vs 53%），
  差异来自 duckdb 可用性与路径判断分支，不影响结论。
- 测试规模：**1058 passed**，耗时约 102–107s（CI，3.11 / 3.12）。
- 覆盖率口径：`source = data, signals, engine, backend, alerts`，
  `omit = tests/*, */__init__.py`（以 `pyproject.toml` 的 `[tool.coverage.run]` 为准；
  旧版本本节的命令带 `-q`，与 `Makefile` 的 `cov` 目标和 CI 不一致，已更正）。
- 与第一版（2026-12-05）相比，`source` 增加了 `alerts` 包，因此 TOTAL 语句基数不同。

## 2. 总体

| 范围 | 文件数 | 语句数 | 已覆盖 | 覆盖率 |
| --- | ---: | ---: | ---: | ---: |
| **TOTAL（data + signals + engine + backend + alerts）** | 96 | 11265 | 9244 | **82.1%** |
| data | 42 | 4539 | 3303 | 72.8% |
| engine | 18 | 2654 | 2455 | 92.5% |
| signals | 10 | 1385 | 1213 | **87.6%** |
| backend | 14 | 1310 | 1016 | **77.6%** |
| alerts | 12 | 1377 | 1257 | **91.3%** |

> 本轮（item 91）只补 5 个零覆盖/低覆盖模块：`alerts/report_runner.py` 0%→97%、
> `backend/selfcheck.py` 0%→94%、`signals/runner.py` 0%→99%、
> `backend/app/buckets.py` 27%→100%、`alerts/indicators.py` 48%→100%。
> 新增 5 个用例文件（tests/alerts/test_report_runner.py、tests/alerts/test_indicators.py、
> tests/backend/test_buckets.py、tests/backend/test_selfcheck.py、
> tests/backend/test_signals_runner.py），共 62 个新用例。
> `backend` 由 71.1% 升至 77.6%，`alerts` 由 85.2% 升至 91.3%。
> `signals` 的 87.6% 已含同期 #62 新增的 bottom_six / xunlong / rotation_five 三个信号
> （10 个文件），不是本轮 item 91 的增量。

## 3. 分模块明细

### data（72.8%）

| 文件 | 覆盖率 |
| --- | ---: |
| data/backfill/backfill.py | 51% |
| data/canonical/assemble.py | 70% |
| data/canonical/verify.py | 69% |
| data/collectors/akshare_collector.py | 71% |
| data/collectors/baostock_collector.py | 42% |
| data/collectors/base.py | 91% |
| data/collectors/schema.py | 87% |
| data/ingest/ingest.py | 47% |
| data/ingest/sources.py | 18% |
| data/limits.py | 90% |
| data/migrate/common.py | 79% |
| data/migrate/constants.py | 100% |
| data/migrate/migrate.py | 92% |
| data/migrate/schema.py | 92% |
| data/migrate/verify.py | 18% |
| data/pipeline/landing.py | 95% |
| data/pipeline/run.py | 0% |
| data/quality/audit.py | 90% |
| data/quality/checks/adj_factor.py | 89% |
| data/quality/checks/as_of.py | 92% |
| data/quality/checks/base.py | 90% |
| data/quality/checks/breadth.py | 95% |
| data/quality/checks/calendar.py | 89% |
| data/quality/checks/delisted.py | 81% |
| data/quality/checks/four_equal.py | 90% |
| data/quality/checks/is_st.py | 89% |
| data/quality/checks/limit.py | 89% |
| data/quality/checks/limit_crowding.py | 86% |
| data/quality/checks/ohlc.py | 90% |
| data/quality/checks/pct_consistency.py | 92% |
| data/quality/checks/pool_calendar.py | 92% |
| data/quality/checks/pool_coverage.py | 89% |
| data/quality/checks/pool_migration_fidelity.py | 89% |
| data/quality/checks/pool_vs_daily_flags.py | 78% |
| data/quality/checks/pre_close_chain.py | 85% |
| data/quality/checks/price_volume.py | 95% |
| data/quality/checks/source_row_fidelity.py | 88% |
| data/quality/patch_missing_rows.py | 62% |
| data/quality/repair_preclose.py | 81% |
| data/quality/report.py | 99% |
| data/quality/restamp_limit_flags.py | 71% |
| data/security_map.py | 100% |

### engine（92.5%）

| 文件 | 覆盖率 |
| --- | ---: |
| engine/backtest.py | 98% |
| engine/calendar.py | 74% |
| engine/cohort.py | 97% |
| engine/costs.py | 97% |
| engine/data.py | 97% |
| engine/demo_signals.py | 92% |
| engine/limits.py | 95% |
| engine/matcher.py | 93% |
| engine/methodology.py | 93% |
| engine/metrics.py | 94% |
| engine/portfolio.py | 97% |
| engine/report.py | 91% |
| engine/robustness.py | 92% |
| engine/runner.py | 81% |
| engine/signal_adapter.py | 91% |
| engine/signals.py | 92% |
| engine/stats.py | 90% |
| engine/walkforward.py | 98% |

### signals（87.6%）

| 文件 | 覆盖率 |
| --- | ---: |
| signals/auxdata.py | 96% |
| signals/base.py | 85% |
| signals/bottom_six.py | 82% |
| signals/longtou_shouyin.py | 93% |
| signals/registry.py | 96% |
| signals/rotation_five.py | 88% |
| signals/runner.py | 99% |
| signals/view.py | 88% |
| signals/xunlong.py | 86% |
| signals/yiyang_chuansixian.py | 84% |

### backend（77.6%）

| 文件 | 覆盖率 |
| --- | ---: |
| backend/app/alerts_api.py | 86% |
| backend/app/auth.py | 96% |
| backend/app/batch_api.py | 100% |
| backend/app/buckets.py | 100% |
| backend/app/business.py | 97% |
| backend/app/db.py | 53% |
| backend/app/main.py | 82% |
| backend/app/reports_api.py | 94% |
| backend/app/risk_api.py | 100% |
| backend/app/signals_api.py | 86% |
| backend/jobs/run_daily.py | 64% |
| backend/jobs/steps.py | 96% |
| backend/jobs/store.py | 78% |
| backend/selfcheck.py | 94% |

### alerts（91.3%）

| 文件 | 覆盖率 |
| --- | ---: |
| alerts/base.py | 90% |
| alerts/context.py | 95% |
| alerts/engine.py | 91% |
| alerts/indicators.py | 100% |
| alerts/replay.py | 95% |
| alerts/report.py | 98% |
| alerts/report_runner.py | 97% |
| alerts/reports.py | 78% |
| alerts/rules/flow_rules.py | 96% |
| alerts/rules/limit_rules.py | 93% |
| alerts/rules/market_rules.py | 100% |
| alerts/runner.py | 66% |

## 4. 低覆盖/零覆盖模块（<50%，后续优先级）

| 模块 | 覆盖率 | 原因 / 备注 |
| --- | ---: | --- |
| `data/pipeline/run.py` | 0% | CLI 编排入口，未测（属 data 域，留给 item 89 之后的一轮） |
| `data/ingest/sources.py` | 18% | 真实网络源，单测只覆盖错误分支 |
| `data/migrate/verify.py` | 18% | 校验脚本，用例少 |
| `data/collectors/baostock_collector.py` | 42% | 长连接/重连路径难 mock |
| `data/ingest/ingest.py` | 47% | 摄取编排分支多 |

> 本轮（item 91）清空了 5 个模块：`alerts/report_runner.py`、`backend/selfcheck.py`、
> `signals/runner.py`、`backend/app/buckets.py`、`alerts/indicators.py` 均已 >50%。
> 剩余 5 个全部属于 `data/` 域，按任务约定等 item 89 合入后再开一轮。
> 边界说明：`data/backfill/backfill.py` 为 51%，不计入本表。

## 5. ruff 存量问题（2026-12-06 已清零）

**现状：无任何豁免。** `[tool.ruff.lint] ignore = ["E501"]` 与整个
`[tool.ruff.lint.per-file-ignores]` 节均已删除。`[tool.ruff]` 只剩 `line-length`、
`target-version`、`extend-exclude`，`[tool.ruff.lint]` 只剩 `select = ["E","F","W"]`，
无任何 ignore。`ruff check .` **全绿**，CI 双绿。

清零由 PR #41 完成（master `7fd0283c`，2026-12-06 04:04:58Z 合入，CI run 47606426571）。

下表是**清理前基线（2026-12-05）**，仅作历史记录，不代表现状：

| 规则 | 基线数量 | 说明 |
| --- | ---: | --- |
| E501 line-too-long | 60 | 行宽 > 100，建议统一 `ruff format` 后清理 |
| F401 unused-import | 6 | 集中在 backend/app/main.py、signals/*、engine/signal_adapter.py |
| F541 f-string 无占位符 | 2 | data/canonical/assemble.py:327-328 |
| E731 lambda 赋值 | 3 | engine/report.py:92、engine/runner.py:98,101 |
| E741 变量名 `l` | 1 | data/ingest/sources.py:129 |
| E402 import 不在文件顶部 | 1 | data/canonical/verify.py:28 |
| F841 未使用变量 | 1 | signals/longtou_shouyin.py:86 |

**实际清理量（#41 实测，与基线有出入）：**

- **E501：100 处**，不是 60 处。基线是手工抽查估算，`ruff check` 全量统计才是准数
  （含 `research/`、`deploy/`、`tests/` 等基线表未覆盖的目录）。
- **F401：7 处**，比基线多 1 处 —— `tests/engine/test_signal_adapter.py:12` 也在豁免表里，
  基线表的「6」漏算了这一处测试文件。
- **E731：4 处**，`engine/report.py` 是两处（:136、:346），不是基线写的 :92 一处。
- F541 / E741 / E402 / F841 数量与基线一致（2 / 1 / 1 / 1）；其中 E741 实测在
  `data/ingest/sources.py:130`（基线表写的是 :129，行号有 1 行偏差）。

合计 **116 处**，分布在 **51** 个文件（alerts 6、backend 3、data 19、deploy 1、engine 5、
research 4、signals 3、tests 10；含基线表未列的 `tests/`、`research/`、`deploy/` 目录）。
口径：`git show 7fd0283^` 的工作树，`ruff check --select E501,F401,F541,E731,E741,E402,F841`
并清空 `lint.ignore` / `lint.per-file-ignores`，保留仓库的 `extend-exclude`。

## 6. CI 与真实数据库依赖

- **无任何测试依赖仓库内真实 db**：所有 SQLite 用例走 `tmp_path` 临时库
  （`tests/data/conftest.py`、`tests/signals/conftest.py`、`tests/engine/test_runner.py` 等）。
- **无网络请求**：AkShare / Baostock 全部通过 `monkeypatch` 打桩。
- `tests/engine/test_runner.py` 读取 `contracts/db-schema.sql`，该文件已入库，CI 可读。
- 结论：**CI 不需要任何数据文件、不需要 skip marker**，`pytest tests` 在干净环境直接绿。

## 7. 重测记录

### 7.1 item 91（覆盖率补齐）

| 项 | 值 |
| --- | --- |
| 测量时间（UTC） | 2026-12-06（CI run 47636263502） |
| 基线 commit | `ec61011`（master，含 #62；分支 `peiqixiaomei/item91-coverage`） |
| Python | 3.11.18 / 3.12.16（CI） |
| 命令 | `python -m pytest tests --cov --cov-report=term-missing` |
| 测试结果 | 1058 passed（3.11 与 3.12 一致） |
| TOTAL 覆盖率 | 82.1%（11265 语句，9244 覆盖） |
| ruff | `python -m ruff check .` → All checks passed! |

本轮改动文件与前后覆盖率：

| 模块 | 前 | 后 | 新用例文件 |
| --- | ---: | ---: | --- |
| `alerts/report_runner.py` | 0% | 97% | `tests/alerts/test_report_runner.py` |
| `alerts/indicators.py` | 48% | 100% | `tests/alerts/test_indicators.py` |
| `backend/selfcheck.py` | 0% | 94% | `tests/backend/test_selfcheck.py` |
| `backend/app/buckets.py` | 27% | 100% | `tests/backend/test_buckets.py` |
| `signals/runner.py` | 0% | 99% | `tests/backend/test_signals_runner.py` |

> `signals/runner.py` 的用例放在 `tests/backend/` 是因为本轮并行任务占用
> `tests/signals/`，避免合并冲突；用例只依赖 `signals.runner` 的 CLI 行为。
> `backend/selfcheck.py` 的 `__main__` 块（172-177 行）不计入，`check_*` 函数本身全部覆盖。

### 7.2 上一版（CI 基线，2026-12-06T03:57Z）

| 项 | 值 |
| --- | --- |
| 测量时间（UTC） | 2026-12-06T03:57Z（CI run 47605733971） |
| master commit | `d709f9622162d58ab6d0be2e1994d33c9bf636b7` |
| Python | 3.11.18 / 3.12.16（CI） |
| 命令 | `python -m pytest tests --cov --cov-report=term-missing` |
| 测试结果 | 877 passed（3.11 与 3.12 一致） |
| ruff | `python -m ruff check .` → All checks passed!（ruff 0.17.5） |

> 本表数字取自 CI 的 coverage 输出（Linux，run 47605733971）。本机 Windows 3.14 上
> `backend/app/db.py` 覆盖率略低（51% vs CI 56%），差异来自 `_duckdb_available()` 的
> try/import 与 `_is_duckdb_file()` 的路径判断分支，不影响结论。

前后对比（第一版为 2026-12-05T11:21Z，commit `6a973efa`）：

| 指标 | 第一版 | 上一版（CI） | 本轮 item 91 | 累计变化 |
| --- | ---: | ---: | ---: | ---: |
| TOTAL 覆盖率 | 69.3% | 79.7% | **82.1%** | +12.8pp |
| TOTAL 语句数 | 4971 | 10199 | 11265 | 基数含新增 `alerts`、`signals` 与后续模块 |
| backend 覆盖率 | 0.0% | 71.1% | **77.6%** | +77.6pp |
| backend 语句数 | 368 | 1286 | 1310 | 新增 auth / jobs / 各 API 模块 |
| 测试用例数 | 239 | 877 | **1058** | +819 |

> TOTAL 语句数大幅上升主要来自三处：`source` 增加 `alerts` 包、`backend` 新增 jobs 与
> auth/business 等模块、`data/quality` 拆出 checks 子包。因此 TOTAL 百分比的提升不能
> 简单理解为「同一批代码覆盖变好」，但 backend 的 0% → 71.1%、以及本轮 5 个模块的
> 补测都是实打实的。item 91 的 82.1% 只改了 tests 与文档，源码未动。
