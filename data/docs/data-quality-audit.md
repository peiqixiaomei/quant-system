# 数据质量巡检（data/quality/audit）

> 契约：`contracts/db-schema.sql` / `contracts/data-dictionary.md` v0.3（只读，不修改）。
> 目标库：`C:/Users/qiaozhilaoge/orca/quant-data/quant.db`（canonical，只读）。
> 代码：`data/quality/audit.py`、`data/quality/checks/*.py`；测试：`tests/data/quality/`。
> 产物：`data/quality/reports/audit_<时间戳>.json|.md`，以及 `.diff.md` 趋势文件（JSON 文件历史，不建库表）。

## 1. 安全红线（硬约束）

- 巡检代码**不 import、不调用任何 baostock 函数**（含 `bs.login()` / `bs.logout()` / `query_*`）。
- 需要数据事实时只读 canonical 库；所有连接一律 `file:{path}?mode=ro`，绝不写库。
- 不联网、不连任何数据源；**巡检全程未发起任何网络请求**。
- 单测同样不联网，全部用 `tmp_path` 构造小库。
- 结果只写 JSON / Markdown 文件，不建库表；`.db` 不入 git。

## 2. 用法

```bash
# 全量巡检并写快照（默认与上一次快照对比）
python -m data.quality.audit --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db

# 只看不写
python -m data.quality.audit --db ... --no-save

# 指定日期范围 / 样本数 / 覆盖率类不降级
python -m data.quality.audit --db ... --start 2024-01-01 --end 2026-12-04 --samples 20 --no-partial

# 提供退市清单（可选；不提供则输出 INFO）
python -m data.quality.audit --db ... --delisted-db <db> --delisted-table stock_basic

# 提供退市整理期区间清单（本地 JSON/CSV：code,start_date,end_date，含首尾）
python -m data.quality.audit --db ... --delist-period-file periods.csv
```

退出码：存在 ERROR 返回 1，否则 0。`--json` 时 stdout 只输出 JSON。

## 3. 检查项（12 项）

| # | id | 级别 | 说明 |
| --- | --- | --- | --- |
| 1 | `pool_coverage` | INFO/WARN | stock_meta 股票池 vs stock_daily 已覆盖 code；按交易所/板块拆分，给未覆盖样本 |
| 2 | `breadth_11buckets` | ERROR/WARN | 逐日 11 档涨跌幅分布合计是否等于当日有效行数；pct_chg 不可解析单列 |
| 3 | `pct_chg_consistency` | ERROR | `|(close/pre_close-1)*100 - pct_chg| > 0.05pp` |
| 4 | `limit_flags` | ERROR/WARN/INFO | 涨跌停标记 vs 价格、越界（非 ST / ST / 复牌 / 退市整理期） |
| 5 | `ohlc_relation` | ERROR | `high < max(open,close)`、`low > min(open,close)`、`high < low`、非正价 |
| 6 | `price_volume` | ERROR | `amount/volume` 与不复权价（`close/adj_factor`）量级/区间一致性 |
| 7 | `four_equal` | WARN | OHLC 四值全等且有成交量、又不在任何板别涨跌停价上 |
| 8 | `adj_factor` | ERROR/WARN | 缺失/非正、递减、单日跳变 >2x 或 <0.5x、同日多值 |
| 9 | `trade_calendar` | ERROR/WARN | 参照表有、stock_daily 缺的交易日；周末数据 |
| 10 | `as_of` | ERROR/WARN | 5 张契约表 as_of 缺失/早于 trade_date/早于收盘/超 30 天未更新 |
| 11 | `is_st` | ERROR/WARN | 逐日 is_st 填充率、全 NULL 股票、部分覆盖、域错误、与 stock_meta 矛盾 |
| 12 | `delisted_coverage` | INFO/WARN | 退市股票是否被 stock_daily 覆盖（幸存者偏差） |

每个问题都带 `impact`（rows/codes/days）与 `samples`（前 N 条原始行）。**没有样本的问题不上报**。

### 3.1 结论行必须带覆盖率

读者只看结论行，所以覆盖率数字写进同一句：

- 有 ERROR → `存在 N 个 ERROR，不建议直接用于回测；当前股票池覆盖 x/y（z%）。`
- 无 ERROR 但覆盖不足 → `无一致性 ERROR，但股票池仅覆盖 x/y（z%），本结论只对已覆盖样本成立，回填完成后必须复跑。`
- 无 ERROR 且覆盖 100% → `可进入回测（无 ERROR，股票池覆盖 x/y）。`

数字动态取自 `pool_coverage` 的 metrics，不写死。

### 3.2 退市整理期：作已知条件，不放宽阈值

ST 越界**绝不放宽 5% 阈值**。用 `--delist-period-file` 声明退市整理期区间后，
只有 `(code, trade_date)` 落在区间内（含首尾）的行降 INFO
（`pct_beyond_st_band_delist_period`）；不在区间内的仍为 WARN。
未提供清单时行为不变、全部 WARN，报告里分别给出「命中降级 N 行 / 仍 WARN M 行」。

## 4. 停牌行口径

停牌行真实形态：`tradestatus=0`、`volume=0`、`amount=0`、OHLC 全等于前收、
`turn` 与 `pctChg` 为**空字符串**（不是 0）。规则：

- 价格类检查（涨跌停、pct 一致性、量级、OHLC、四值全等）**跳过** `volume<=0 / NULL / 空串` 的行。
- `pct_chg` 空串 / NULL / 文本一律视为**缺失**，不当 0、不计为不一致。
- 四值全等检查：`volume=0` 不报；`volume>0` 且收盘价落在 5%/10%/20%/30% 任一板别涨跌停价上不报（一字板）；否则 WARN。

## 5. 涨跌停口径

- 主板 10%、ST 主板 5%、创业板/科创板（300/301/688/689）20%、北交所 30%。
- 上市前 5 个交易日无涨跌幅限制（按该股第几个交易日判定，`seq<=5` 跳过）。
- 长期停牌（距上一交易日 >10 天）复牌首日不受限 → 归 `resume_after_suspension` INFO。
- 退市整理期按 10% 限价但 `is_st` 仍为 1 → 归 `pct_beyond_st_band` WARN，需人工确认。
- 涨跌停价用 Python `Decimal` `ROUND_HALF_UP` 计算，不用 SQLite `ROUND`（浮点会把 2.565 算成 2.56）。

## 6. 退市股票缺失（幸存者偏差）

- 优先读库内已有的元数据/缓存清单（`stock_basic` 等含 `outDate`/`out_date`/`delist_date` 的表），
  或用 `--delisted-db` 指定只读库与表名。
- 拿不到清单时输出一条 INFO `delisted_list_unavailable`：**待回填完成后可查**，并写明已知事实。
- **不为此连 Baostock**。Baostock 能拉到已退市股票日线（sh.600001 退市 2009-12-29、sz.000003 退市 2002-06-14），
  因此**修复成本是股票池口径问题，不是数据源问题**。
- 拿到清单时报 `delisted_uncovered`（回填未完成时降级 INFO，但数量与样本必须报出）。

## 7. 趋势 diff

每次快照存 JSON，`--diff previous`（默认）按 `fingerprint = check_id|kind|entity` 对比上一次：
`added` / `resolved` / `persisting`，写 `.diff.md`。不建库表，历史即 `reports/` 下的 JSON 文件。

## 8. 真实库巡检结果（2026-12-05 22:25，回填进行中）

`ERROR 0 / WARN 3 / INFO 3`（`reports/audit_20261205_222516.*`）：

**结论行原文**：

> 无一致性 ERROR，但股票池仅覆盖 1014/5327（19.0%），本结论只对已覆盖样本成立，回填完成后必须复跑。

**pool_coverage 指标**：池 5327 只、覆盖 1014、缺 4313、覆盖率 19.0%；
按交易所 SH 2363→5（0.2%）、SZ 2964→1009（34.0%）；
按板块 主板 3279→1011（30.8%）、创业板 1428→2（0.1%）、科创板 620→1（0.2%）。

| 级别 | 检查/类型 | 影响面 | 结论 |
| --- | --- | --- | --- |
| INFO | `pool_coverage/pool_uncovered` | 4313/5327 未覆盖 | 回填未完成，降级 INFO，数字必须报出 |
| WARN | `limit_flags/pct_beyond_st_band` | 307 行 | 命中退市整理期降级 0 行、仍 WARN 307 行；未提供清单，无法确认 |
| INFO | `limit_flags/resume_after_suspension` | 8 行 | 长期停牌复牌首日，属真实行情 |
| WARN | `adj_factor/adj_missing` | 4 行 / 3 只 | 无法还原不复权价 |
| WARN | `adj_factor/adj_jump` | 2 处 / 2 只 | 需人工确认是否对应除权 |
| INFO | `delisted_coverage/delisted_list_unavailable` | — | 退市清单不可得，待回填后可查 |

**无发现的检查项（如实报）**：breadth（1496 天全合规）、pct_chg 一致性（1,422,626 行 0 违规）、
涨跌停标记与价格（0 处不符）、OHLC（1,422,626 行 0 违规）、amount/volume 量级（0 违规，4 行因缺 adj 跳过）、
四值全等（5179 行全为一字板，0 可疑）、交易日历（参照 837 天，0 缺失、0 周末数据）、
as_of（5 表 100% 覆盖、0 倒挂）、is_st（100% 填充、0 全 NULL、0 域错误、0 meta 矛盾）。

## 9. 测试

`tests/data/quality/` 每个检查都造「合规」「不合规」两种数据；另为 `data/quality/report.py` 补了 8 个测试。

```bash
python -m pytest tests/data/quality -o addopts="" -q
python -m pytest tests -o addopts="" -q   # 全仓不回退
python -m ruff check .
```
