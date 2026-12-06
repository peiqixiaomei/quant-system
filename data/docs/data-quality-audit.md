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

## 3. 检查项（18 项）

| # | id | 级别 | 说明 |
| --- | --- | --- | --- |
| 1 | `pool_coverage` | INFO/WARN | stock_meta 股票池 vs stock_daily 已覆盖 code；按交易所/板块拆分，给未覆盖样本 |
| 2 | `pool_migration_fidelity` | ERROR/INFO | 迁移无损交叉验证：limit_up_pool vs 旧库 st_limit_stock（zt→up/dt→down/zb→break） |
| 3 | `source_row_fidelity` | ERROR/INFO | canonical stock_daily vs 旧库 st_stock_daily 逐行覆盖比对 |
| 4 | `pool_calendar` | ERROR/WARN/INFO | 池表日期差集（按年）、board_count 语义、字段可用性、池表 code 覆盖 |
| 5 | `pool_vs_daily_flags` | INFO/WARN | G10：涨停池与日线涨跌停标记的口径独立性（只比已覆盖交集） |
| 6 | `limit_crowding` | WARN | 涨停拥挤度：单日 up>300 或（up>=100 且二板+占比>0.5） |
| 7 | `breadth_11buckets` | ERROR/WARN | 逐日 11 档涨跌幅分布合计是否等于当日有效行数；pct_chg 不可解析单列 |
| 8 | `pct_chg_consistency` | ERROR | `|(close/pre_close-1)*100 - pct_chg| > 0.05pp` |
| 9 | `pre_close_chain` | ERROR/INFO | pre_close 是否等于上一交易日 close（复权按因子换算）+ 链式涨幅自洽 |
| 10 | `limit_flags` | ERROR/WARN/INFO | 涨跌停标记 vs 价格、越界（非 ST / ST / 复牌 / 退市整理期） |
| 11 | `ohlc_relation` | ERROR | `high < max(open,close)`、`low > min(open,close)`、`high < low`、非正价 |
| 12 | `price_volume` | ERROR | `amount/volume` 与不复权价（`close/adj_factor`）量级/区间一致性 |
| 13 | `four_equal` | WARN | OHLC 四值全等且有成交量、又不在任何板别涨跌停价上 |
| 14 | `adj_factor` | ERROR/WARN | 缺失/非正、递减、单日跳变 >2x 或 <0.5x、同日多值 |
| 15 | `trade_calendar` | ERROR/WARN | 参照表有、stock_daily 缺的交易日；周末数据 |
| 16 | `as_of` | ERROR/WARN | 5 张契约表 as_of 缺失/早于 trade_date/早于收盘/超 30 天未更新 |
| 17 | `is_st` | ERROR/WARN | 逐日 is_st 填充率、全 NULL 股票、部分覆盖、域错误、与 stock_meta 矛盾 |
| 18 | `delisted_coverage` | INFO/WARN | 退市股票是否被 stock_daily 覆盖（幸存者偏差） |

每个问题都带 `impact`（rows/codes/days）与 `samples`（前 N 条原始行）。**没有样本的问题不上报**。

### 3.1 结论行必须带覆盖率

读者只看结论行，所以覆盖率数字写进同一句：

- 有 ERROR → `存在 N 个 ERROR，不建议直接用于回测；当前 stock_daily 覆盖 x/y（z%）；池表不受本次回填影响：…。`
- 无 ERROR 但覆盖不足 → `无一致性 ERROR，但 stock_daily 仅覆盖 x/y（z%），本结论只对已覆盖样本成立，回填完成后必须复跑；池表不受本次回填影响：…。`
- 无 ERROR 且覆盖 100% → `可进入回测（无 ERROR，stock_daily 覆盖 x/y）。`

数字动态取自 `pool_coverage` 与 `pool_calendar.code_coverage` 的 metrics，不写死。
「覆盖不足仅限已覆盖样本」只挂在 stock_daily 上；limit_up_pool / fund_flow 等池表
覆盖良好（实测 93.0% / 98.2%），必须在结论里单独点明，避免读者误以为它们也不可用。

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
- **停牌判据以 volume 为准，不只看 `tradestatus`**：2024-06-13 实测该字段对 4 只正常成交的股票
  （600647 +9.15%、600766 −10.00%）也返回 0，回填若只按状态字段丢行会造成真实丢行。
  现行口径见 `data/backfill/backfill.py::is_suspended`（`tradestatus != 1` 且 volume 为空/0 才算停牌）。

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

## 8. 真实库巡检结果（2026-12-06 00:34，回填进行中）

`ERROR 3 / WARN 4 / INFO 11`（`reports/audit_20261206_003445.*`）：

**结论行原文**：

> 存在 3 个 ERROR，不建议直接用于回测；当前 stock_daily 覆盖 1340/5327（25.2%）；池表不受本次回填影响：limit_up_pool 4953/5327（93.0%）、fund_flow 5229/5327（98.2%）、lhb_seat 661/5327（12.4%）。

**ERROR 明细（这正是巡检该起的作用——ERROR 0 只代表检查项没覆盖到那层）**：

| 检查/类型 | 行数 | 样本 |
| --- | ---: | --- |
| `pre_close_chain/pre_close_adj_boundary_off_by_one` | 3 | 000981.SZ 2022-02-25、002546.SZ 2022-03-31、002759.SZ 2022-03-29 |
| `pre_close_chain/chain_pct_mismatch` | 4 | 上述 3 行 + 002087.SZ 2024-06-14（缺 06-13 致链式 −5.88% 而 pct_chg 0） |
| `source_row_fidelity/source_row_missing` | 1 | 002087.SZ 2024-06-13（旧库 close 0.16，canonical 整行缺失） |

> **计数口径**：ERROR 的 `impact` 按 finding 分别计数，**跨 finding 可能有重叠行**
> ——当前 `off_by_one` 3 行与 `chain_pct_mismatch` 4 行重叠 3 行（同一批断链行同时
> 触发链式矛盾）。去重后的独立问题行数是 3 + 4 − 3 + 1（`source_row_missing`）= **5 行**，
> 不是各行相加的 8 行。

**3 行断链的共同根因**：全部满足 `pre_close == prev_close × adj_now / adj_next`，
且都是「次日 adj_factor 发生变化」的那一天——除权边界上 pre_close 派生用了**次日**
复权因子，不是随机脏数据。实测值：

| 代码/日期 | 计算 | 实际 pre_close |
| --- | --- | ---: |
| 000981.SZ 2022-02-25 | 2.10 × 0.6 / 1.0 = 1.26 | 1.26 |
| 002546.SZ 2022-03-31 | 4.04987736 × 0.888131 / 0.912134 = 3.943304 | 3.94330164 |
| 002759.SZ 2022-03-29 | 26.74772296 × 0.958013 / 0.971231 = 26.383699 | 26.38367802 |

修复点在**回填的 pre_close 派生逻辑**，不是价格本身。

**pre_close_chain 指标**：检查 1,904,771 行；除权边界差一位 3、其余断链 0、链式矛盾 4、
prev_adj NULL 不可判定 4、adj 切换日换算成立 5,446、长停牌 gap>10 天 0。
**source_row_fidelity 指标**：canonical 1,904,630 行 / 1340 只；旧库 1,079,545 行；
源有而 canonical 无 1 行；canonical 有而旧库无 825,086 行（2020-2021 旧数据段，INFO）。

## 9. 历史结果（2026-12-05 23:55，回填进行中）

`ERROR 0 / WARN 4 / INFO 9`（`reports/audit_20261205_235528.*`）：

**结论行原文**：

> 无一致性 ERROR，但 stock_daily 仅覆盖 1235/5327（23.2%），本结论只对已覆盖样本成立，回填完成后必须复跑；池表不受本次回填影响：limit_up_pool 4953/5327（93.0%）、fund_flow 5229/5327（98.2%）、lhb_seat 661/5327（12.4%）。

| 级别 | 检查/类型 | 影响面 | 结论 |
| --- | --- | --- | --- |
| INFO | `pool_coverage/pool_uncovered` | stock_daily 覆盖 1235/5327 | 回填未完成，降级 INFO，数字必须报出 |
| INFO | `pool_migration_fidelity/migration_dedup_merge` | 203 条 | 主键去重 + 优先级合并，符合迁移规则 |
| INFO | `pool_migration_fidelity/migration_source_gap_day` | 130 条（2026-12-03：up 88/down 15/break 27） | 源库整日无数据，来自新采集，非迁移丢失 |
| INFO | `pool_calendar/pool_missing_days` | limit_up_pool 缺 29 天（2023:26、2026:3）、fund_flow 缺 1 天 | 源端缺失，非迁移丢失 |
| INFO | `pool_calendar/table_insufficient` | sector_daily rank/up_count/down_count 全 NULL、amount 2371/98634；lhb_seat 仅 25 天 | 不足以支撑板块/龙虎榜结论 |
| INFO | `pool_vs_daily_flags/pool_vs_daily_caliber` | 交集 35,038 对 / 1203 只；涨停分歧 4.8%、跌停 12.3% | 口径独立，不反推 |
| WARN | `limit_crowding/limit_up_crowded` | 4 天（516/372/417/226） | 已人工核对为真实行情 |
| WARN | `limit_flags/pct_beyond_st_band` | 507 行 | 降级 0 行、仍 WARN 507 行；未提供清单，无法确认 |
| INFO | `limit_flags/resume_after_suspension` | 9 行 | 长期停牌复牌首日，属真实行情 |
| WARN | `adj_factor/adj_missing` | 4 行 / 3 只 | 无法还原不复权价 |
| WARN | `adj_factor/adj_jump` | 3 处 | 需人工确认是否对应除权 |
| INFO | `delisted_coverage/delisted_list_unavailable` | — | 退市清单不可得，待回填后可查 |

**迁移无损交叉验证（三方向闭合，真丢失 0）**：

| 类型 | 源库 | 池 | src_only | pool_only | 交集 |
| --- | ---: | ---: | ---: | ---: | ---: |
| up | 37766 | 37854 | 0 | 88 | 37766 |
| down | 15777 | 15792 | 0 | 15 | 15777 |
| break | 41054 | 40878 | 203（全部同日有 zt/dt） | 27 | 40851 |

**无发现的检查项（如实报）**：breadth（1496 天全合规）、pct_chg 一致性（0 违规）、
涨跌停标记与价格（0 处不符）、OHLC（0 违规）、amount/volume 量级（0 违规，4 行因缺 adj 跳过）、
四值全等（全为一字板，0 可疑）、交易日历（0 缺失、0 周末数据）、
as_of（5 表 100% 覆盖、0 倒挂）、is_st（100% 填充、0 全 NULL、0 域错误、0 meta 矛盾）、
board_count 语义（0 违反）。

## 10. 测试

`tests/data/quality/` 每个检查都造「合规」「不合规」两种数据；另为 `data/quality/report.py` 补了 8 个测试。

```bash
python -m pytest tests/data/quality -o addopts="" -q
python -m pytest tests -o addopts="" -q   # 全仓不回退
python -m ruff check .
```
