# 覆盖率基线 & 工程化存量清单（T17 / B8）

> 生成日期：2026-12-05。**本文件只记录基线，不设门槛**（`fail_under = 0`）。
> 后续任何 PR 不应让以下数字显著下降；覆盖率提升不在本期范围。

## 1. 运行环境与命令

```bash
pip install -e ".[dev]"
python -m pytest tests -q --cov --cov-report=term-missing
```

- 本机实测：Python 3.14.7（项目要求 `>=3.11`；CI 矩阵为 3.11 / 3.12）。
- 测试规模：**239 passed**，耗时约 7–8s。
- 覆盖率口径：`source = data, signals, engine, backend`，`omit = tests/*, */__init__.py`。

## 2. 总体

| 范围 | 语句数 | 已覆盖 | 覆盖率 |
| --- | ---: | ---: | ---: |
| **TOTAL（data + signals + engine + backend）** | 4971 | 3446 | **69.3%** |
| data | 2355 | 1498 | 63.6% |
| engine | 1554 | 1417 | 91.2% |
| signals | 694 | 531 | 76.5% |
| backend | 368 | 0 | **0.0%** |

> `backend` 为 0% 是因为 `tests/` 下没有任何 backend 用例（只有 `backend/selfcheck.py`
> 手工自检脚本，未纳入 pytest）。**这是已知空白，不是回归**，后续由 B5 补 API 测试。

## 3. 分模块明细

### data（63.6%）

| 文件 | 覆盖率 |
| --- | ---: |
| data/backfill/backfill.py | 39% |
| data/canonical/assemble.py | 70% |
| data/canonical/verify.py | 69% |
| data/collectors/akshare_collector.py | 71% |
| data/collectors/baostock_collector.py | 41% |
| data/collectors/base.py | 91% |
| data/collectors/schema.py | 87% |
| data/ingest/ingest.py | 47% |
| data/ingest/sources.py | 18% |
| data/migrate/common.py | 85% |
| data/migrate/constants.py | 100% |
| data/migrate/migrate.py | 92% |
| data/migrate/schema.py | 92% |
| data/migrate/verify.py | 18% |
| data/pipeline/landing.py | 97% |
| data/pipeline/run.py | 0% |
| data/quality/report.py | 96% |

### engine（91.2%）

| 文件 | 覆盖率 |
| --- | ---: |
| engine/backtest.py | 90% |
| engine/calendar.py | 74% |
| engine/cohort.py | 96% |
| engine/data.py | 93% |
| engine/demo_signals.py | 92% |
| engine/limits.py | 97% |
| engine/matcher.py | 92% |
| engine/metrics.py | 94% |
| engine/portfolio.py | 97% |
| engine/report.py | 87% |
| engine/runner.py | 82% |
| engine/signal_adapter.py | 91% |
| engine/signals.py | 92% |
| engine/walkforward.py | 98% |

### signals（76.5%）

| 文件 | 覆盖率 |
| --- | ---: |
| signals/auxdata.py | 98% |
| signals/base.py | 82% |
| signals/longtou_shouyin.py | 92% |
| signals/registry.py | 81% |
| signals/runner.py | 0% |
| signals/view.py | 78% |
| signals/yiyang_chuansixian.py | 84% |

### backend（0.0%）

| 文件 | 覆盖率 |
| --- | ---: |
| backend/app/buckets.py | 0% |
| backend/app/db.py | 0% |
| backend/app/main.py | 0% |
| backend/app/signals_api.py | 0% |
| backend/selfcheck.py | 0% |

## 4. 低覆盖/零覆盖模块（后续优先级）

| 模块 | 覆盖率 | 原因 / 备注 |
| --- | ---: | --- |
| `backend/**` | 0% | 无 pytest 用例，仅 `selfcheck.py` 手工跑 |
| `data/pipeline/run.py` | 0% | CLI 编排入口，未测 |
| `signals/runner.py` | 0% | CLI 入口，未测 |
| `data/ingest/sources.py` | 18% | 真实网络源，单测只覆盖错误分支 |
| `data/migrate/verify.py` | 18% | 校验脚本，用例少 |
| `data/backfill/backfill.py` | 39% | 大批量回填逻辑 |
| `data/collectors/baostock_collector.py` | 41% | 长连接/重连路径难 mock |

## 5. ruff 存量问题（未在本期修复）

第一版 CI 只启用 `E, F, W` 且 `ignore = ["E501"]`，并用
`[tool.ruff.lint.per-file-ignores]` 精确豁免 11 个存量文件（见 `pyproject.toml`）。
当前 `ruff check .` **全绿**。待清理项：

| 规则 | 数量 | 说明 |
| --- | ---: | --- |
| E501 line-too-long | 60 | 行宽 > 100，建议统一 `ruff format` 后清理 |
| F401 unused-import | 6 | 集中在 backend/app/main.py、signals/*、engine/signal_adapter.py |
| F541 f-string 无占位符 | 2 | data/canonical/assemble.py:327-328 |
| E731 lambda 赋值 | 3 | engine/report.py:92、engine/runner.py:98,101 |
| E741 变量名 `l` | 1 | data/ingest/sources.py:129 |
| E402 import 不在文件顶部 | 1 | data/canonical/verify.py:28 |
| F841 未使用变量 | 1 | signals/longtou_shouyin.py:86 |

清理原则：一次一类规则，先删 `per-file-ignores` 对应行，再修代码，CI 保持绿。

## 6. CI 与真实数据库依赖

- **无任何测试依赖仓库内真实 db**：所有 SQLite 用例走 `tmp_path` 临时库
  （`tests/data/conftest.py`、`tests/signals/conftest.py`、`tests/engine/test_runner.py` 等）。
- **无网络请求**：AkShare / Baostock 全部通过 `monkeypatch` 打桩。
- `tests/engine/test_runner.py` 读取 `contracts/db-schema.sql`，该文件已入库，CI 可读。
- 结论：**CI 不需要任何数据文件、不需要 skip marker**，`pytest tests` 在干净环境直接绿。
