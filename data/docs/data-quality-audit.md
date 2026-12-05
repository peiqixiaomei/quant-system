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
```

退出码：存在 ERROR 返回 1，否则 0。`--json` 时 stdout 只输出 JSON。

## 3. 检查项（11 项）

| # | id | 级别 | 说明 |
| --- | --- | --- | --- |
| 1 | `breadth_11buckets` | ERROR/WARN | 逐日 11 档涨跌幅分布合计是否等于当日有效行数；pct_chg 不可解析单列 |
| 2 | `pct_chg_consistency` | ERROR | `|(close/pre_close-1)*100 - pct_chg| > 0.05pp` |
| 3 | `limit_flags` | ERROR/WARN/INFO | 涨跌停标记 vs 价格、越界（非 ST / ST / 复牌） |
| 4 | `ohlc_relation` | ERROR | `high < max(open,close)`、`low > min(open,close)`、`high < low`、非正价 |
| 5 | `price_volume` | ERROR | `amount/volume` 与不复权价（`close/adj_factor`）量级/区间一致性 |
| 6 | `four_equal` | WARN | OHLC 四值全等且有成交量、又不在任何板别涨跌停价上 |
| 7 | `adj_factor` | ERROR/WARN | 缺失/非正、递减、单日跳变 >2x 或 <0.5x、同日多值 |
| 8 | `trade_calendar` | ERROR/WARN | 参照表有、stock_daily 缺的交易日；周末数据 |
| 9 | `as_of` | ERROR/WARN | 5 张契约表 as_of 缺失/早于 trade_date/早于收盘/超 30 天未更新 |
| 10 | `is_st` | ERROR/WARN | 逐日 is_st 填充率、全 NULL 股票、部分覆盖、域错误、与 stock_meta 矛盾 |
| 11 | `delisted_coverage` | INFO/WARN | 退市股票是否被 stock_daily 覆盖（幸存者偏差） |

每个问题都带 `impact`（rows/codes/days）与 `samples`（前 N 条原始行）。**没有样本的问题不上报**。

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

## 8. 真实库巡检结果（2026-12-05）

`ERROR 0 / WARN 3 / INFO 2`（`reports/audit_20261205_220622.*`）：

| 级别 | 检查/类型 | 影响面 | 结论 |
| --- | --- | --- | --- |
| WARN | `limit_flags/pct_beyond_st_band` | 305 行 / 42 只 / 91 天 | 退市整理期按 10% 限价，需人工确认 |
| INFO | `limit_flags/resume_after_suspension` | 7 行 / 7 只 / 6 天 | 长期停牌复牌首日，属真实行情 |
| WARN | `adj_factor/adj_missing` | 4 行 / 3 只 | 无法还原不复权价 |
| WARN | `adj_factor/adj_jump` | 2 处 / 2 只 | 需人工确认是否对应除权 |
| INFO | `delisted_coverage/delisted_list_unavailable` | — | 退市清单不可得，待回填后可查 |

**无发现的检查项（如实报）**：breadth（1496 天全合规）、pct_chg 一致性（1,368,553 行 0 违规）、
涨跌停标记与价格（0 处不符）、OHLC（0 违规）、amount/volume 量级（0 违规，4 行因缺 adj 跳过）、
四值全等（4990 行全为一字板，0 可疑）、交易日历（参照 837 天，0 缺失、0 周末数据）、
as_of（5 表 100% 覆盖、0 倒挂）、is_st（1,371,544 行 100% 填充、0 全 NULL、0 域错误、0 meta 矛盾）。

## 9. 测试

`tests/data/quality/` 每个检查都造「合规」「不合规」两种数据；另为 `data/quality/report.py` 补了 8 个测试。

```bash
python -m pytest tests/data/quality -o addopts="" -q
python -m pytest tests -o addopts="" -q   # 全仓不回退
python -m ruff check .
```
