# alerts —— 收盘后批量预警引擎

只做**收盘后批量**评估：每个交易日收盘后跑一次，产出预警实例落库，`GET /alerts` 读取。
不做盘中轮询、不做实时推送、不接券商实盘。

- 契约：`GET /alerts` 已在 `contracts/openapi.yaml` v0.4 定稿；报告接口
  `GET /reports` / `GET /reports/{date}` 见 v0.6（`contracts/CHANGELOG.md`）。
- 数据：`stock_daily`（含 `is_st` 逐日历史、`turnover`、`adj_factor`）。
- 表结构：`alerts/schema.sql`（`alert_rule` / `alert`）。

## 结构

```
alerts/
  base.py          # RuleSpec 声明、Rule 基类、参数校验、严重度
  context.py       # Dataset（区间日线）+ MarketContext（as-of 只读视图，越界抛 AsOfViolation）
  indicators.py    # 连板序列、区间涨幅等纯函数
  rules/           # 7 条内置规则（limit_rules / flow_rules / market_rules）
  engine.py        # run_day / run_range + AlertStore（幂等 upsert）
  replay.py        # 历史回放：1/3/5 日超额、按日聚类 t 值（附 iid 对照）、胜率、触发频率
  runner.py        # CLI：list / run / replay
  schema.sql       # 预警落库表结构

  report.py        # 报告生成：确定性模板 + 数据填充（日报 / 研究报告）
  reports.py       # 报告落库与构建入口（report 表，幂等 upsert）
  reports_schema.sql  # 报告落库表结构
  report_runner.py # 报告 CLI：build / show / list
```

## 设计要点

**声明式规则。** 每条规则是一个 `RuleSpec`：

| 字段 | 含义 |
|---|---|
| `id` / `name` / `version` | 唯一标识与版本（落库带版本，便于审计） |
| `condition` | 触发条件（人可读，测试逐条对照实现） |
| `why` | 为什么对交易者有用（含回放证据摘要） |
| `inputs` | 数据依赖（数据集 + 字段） |
| `params` | 参数（类型/默认值/上下限/枚举），运行时可覆盖 |
| `severity` | `info` / `low` / `medium` / `high` |
| `scope` | `symbol`（个股）或 `market`（市场级，`symbol=MARKET`） |
| `status` | `active` / `watch` / `retired`（回放后据实标注） |
| `as_of_rule` | 防未来函数口径说明 |

引擎不认识具体规则：`run_day(dataset, trade_date, rule_ids=None)` 遍历注册表，
单条规则抛错只记进 `errors`，不影响其它规则。

**防未来函数（三层）。**
1. 规则只能通过 `MarketContext` 取数，`as_of = trade_date`；
2. `bars/series/bar/previous/prior_bars/recent/trading_days_before/market_limit_counts`
   全部先过 `_check(date)`，`date > as_of` 直接抛 `AsOfViolation`；
3. `Rule.evaluate` 再校验 `ctx.as_of == trade_date`。
测试 `test_engine_never_reads_future_data` 用「物理删除 T 之后的数据再评估，结果必须逐字节一致」验证。
回放用的未来收益只在 `replay.py` 里事后计算，不回流到任何规则或证据字段。

**涨停/跌停判定不依赖数据源标记。** 回填期 `is_limit_up/is_limit_down` 有缺口
（2026-12-01 涨停：复算 25 家、标记 21 家；2026-12-04 跌停：复算 22 家、标记 19 家），统一按
`前收 × (1 ± 幅度)` 四舍五入到分（`Decimal ROUND_HALF_UP`，非银行家舍入）复算；
幅度：非 ST 主板 10%，主板 ST 2026-07-06 前 5%、当天起 10%（沪深同断点），
创业板/科创板 20%，北交所 30%。`is_st` 未知时按非 ST。
断点依据沪深交易所 2026 年修订《交易规则》，canonical 与 `limit_up_pool` 双侧实测验证；
`limit_rate` 按 `Bar.trade_date` 判定，不传日期时按最新规则。口径唯一来源
`engine.limits.limit_band_pct`。

**容差注意。** 本模块封板/触板判定容差为半分钱（0.005 元，`_TOL`），与数据层
`0.011`（`data/quality`、`data/migrate`）和撮合层 `0.0051`（`engine.limits.TICK_EPS`）
不同。三处容差口径不一致是既有状态，非本模块引入；跨模块对账时需留意。

**幂等。** `alert` 表主键 `(rule_id, trade_date, symbol, evidence_key)`；
`save_day` 先删当日该批规则的旧行再 upsert，因此同一天重跑结果完全一致，
参数收紧导致某些预警消失时也会被清掉。`alert_id` 是
`uuid5(rule_id|trade_date|symbol|evidence_key)`，重跑生成同一 id。
测试 `test_run_day_is_idempotent_in_store`、`test_store_removes_stale_alerts_when_params_change` 覆盖。

## 规则清单（7 条）

回放区间 2024-01-02 ~ 2026-12-04（708 个交易日，全市场 5327 只股票）。
收益口径：复权收盘（close × adj_factor）从 T 日收盘到 T+n 日收盘；
超额 = 个股收益 − 同期全市场等权平均收益。

**统计口径（2026-12-06 起）**：同日多条预警共享同一市场冲击、彼此不独立，
t 值改用按 `trade_date` 聚类的标准误：

```
se_cluster = sqrt( G/(G-1) * Σ_g (Σ_{i∈g}(x_i − mean))² ) / N
```

G 为触发交易日数，N 为样本数。iid 标准误（`sd/√N`）忽略同日相关性、系统性低估，
**只保留作与历史数字对照**；显著性一律以 `t(cluster)` 为准。

| id | 名称 | 严重度 | scope | status | 触发条件 |
|---|---|---|---|---|---|
| `high_position_zhaban` | 高位炸板 | high | symbol | active | 触板未封，且前 20 日复权涨幅 ≥ 40% |
| `streak_height_first` | 连板高度首达 | info | symbol | watch | 连板数首达 5 板（前 20 日未达过） |
| `st_designation` | ST 戴帽 | high | symbol | active | `is_st` 0→1 |
| `st_removal` | ST 摘帽 | medium | symbol | watch | `is_st` 1→0 |
| `abnormal_turnover` | 异常换手 | medium | symbol | active | 换手 ≥ 8 倍前 20 日均值，且 ≥ 15% |
| `limit_down_surge` | 跌停家数骤增 | high | market | watch | 跌停家数 ≥ 2 倍前 20 日均值且 ≥ 10 家 |
| `limit_up_surge` | 涨停家数骤增 | medium | market | watch | 涨停家数 ≥ 1.5 倍前 20 日均值且 ≥ 20 家 |

### 为什么对交易者有用（逐条）

括号内为 `t(cluster)`；iid t 见下表，仅作对照。

1. **高位炸板**：封单被砸开说明接力资金撤退，在已涨 40% 的位置出现往往是短线见顶的第一手证据。
   回放：1/3/5 日超额 **-1.00% / -1.97% / -2.62%**（聚类 t = -5.53 / -6.69 / -7.06）。
2. **连板高度首达**：连板高度是情绪温度计，高度打开后题材扩散概率上升。
   回放：1/3/5 日超额 **+2.65% / +3.78% / +2.96%**（聚类 t = +7.97 / +5.68 / +3.23），
   三个持有期均显著为正；但触发后能否以合理价格成交未纳入回放，故仍标 `watch`，
   只作情绪观察与持仓管理。
3. **ST 戴帽**：涨跌幅从 10% 缩到 5%，被动指数/机构资金强制退出。
   回放：超额 **-4.65% / -8.03% / -9.15%**，聚类 t = **-8.47 / -5.54 / -4.40**
   （iid t 为 -13.85 / -11.86 / -10.30，聚类后缩水但仍稳健显著），
   三个持有期全部在 1% 水平显著，是当前样本下最强的负面信号之一。
4. **ST 摘帽**：恢复 10% 涨跌幅，理论利好。回放：+0.52% / -0.32% / -1.05%，
   聚类 t = 0.87 / -0.36 / -1.00，样本 216 次。**全量样本上方向不稳定**，
   3d/5d 超额转负且不显著，维持 `watch` 但不再声称方向。
5. **异常换手**：筹码在极短时间大规模换手，通常是派发/接力失败。
   回放：超额 **-1.85% / -3.91% / -5.20%**（聚类 t = -9.02 / -11.04 / -12.87）。
6. **跌停家数骤增**：恐慌扩散的直接度量，用于降仓与收紧止损。
   回放：指数方向超额 **+0.26% / +0.42% / +0.54%（聚类 t = 1.02 / 0.97 / 1.01，仍无方向性）**，
   定位为波动/风险提示，维持 `watch`，不做方向判断。
7. **涨停家数骤增**：赚钱效应扩散。回放：+0.64% / +1.73% / +2.33%，
   聚类 t = 1.77 / **2.52 / 2.70**，**3d/5d 在全量样本上首次显著为正**，
   可作升级 `active` 的候选；但触发仅 57 次、占 8.1% 天数，样本仍薄，建议再观察一段。
   当前 status 仍为 `watch`（契约字段未改）。

## 回放结果（2024-01-02 ~ 2026-12-04，708 个交易日）

| 规则 | 触发天数 | 聚类数 | 1d 超额 | 3d 超额 | 5d 超额 | 1d t(cluster) | 3d t(cluster) | 5d t(cluster) | 1d t(iid) | 3d t(iid) | 5d t(iid) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| high_position_zhaban | 624 | 619~623 | -1.00% | -1.97% | -2.62% | -5.53 | -6.69 | -7.06 | -9.22 | -10.38 | -10.87 |
| st_designation | 98 | 96~97 | -4.65% | -8.03% | -9.15% | -8.47 | -5.54 | -4.40 | -13.85 | -11.86 | -10.30 |
| abnormal_turnover | 586 | 581~584 | -1.85% | -3.91% | -5.20% | -9.02 | -11.04 | -12.87 | -10.51 | -13.05 | -14.59 |
| streak_height_first | 348 | 345~348 | +2.65% | +3.78% | +2.96% | +7.97 | +5.68 | +3.23 | +8.35 | +5.62 | +3.19 |
| st_removal | 128 | 125~128 | +0.52% | -0.32% | -1.05% | +0.87 | -0.36 | -1.00 | +1.02 | -0.37 | -1.03 |
| limit_up_surge | 57 | 56~57 | +0.64% | +1.73% | +2.33% | +1.77 | +2.52 | +2.70 | +1.77 | +2.52 | +2.70 |
| limit_down_surge | 83 | 82 | +0.26% | +0.42% | +0.54% | +1.02 | +0.97 | +1.01 | +1.02 | +0.97 | +1.01 |

注：t 值为按 trade_date 聚类的标准误；iid t 列仅作对照，显著性以 t(cluster) 为准。

## 触发频率（708 个交易日）

| 规则 | 触发天数 | 占比 | 触发条数 | 活跃日均条数 | 每天都触发 |
|---|---:|---:|---:|---:|---|
| abnormal_turnover | 586 | 82.8% | 1746 | 2.98 | 否 |
| high_position_zhaban | 624 | 88.1% | 3859 | 6.18 | 否 |
| limit_down_surge | 83 | 11.7% | 83 | 1.00 | 否 |
| limit_up_surge | 57 | 8.1% | 57 | 1.00 | 否 |
| st_designation | 98 | 13.8% | 342 | 3.49 | 否 |
| st_removal | 128 | 18.1% | 216 | 1.69 | 否 |
| streak_height_first | 348 | 49.2% | 606 | 1.74 | 否 |

没有「每天都触发」的规则，但全量样本下触发面显著变宽：`abnormal_turnover` 从回填期的
55.9% 升到 **82.8%**，`high_position_zhaban` 从 72.5% 升到 **88.1%**，几乎天天触发，
作为预警的实用价值下降。若要收紧，可提高 `abnormal_turnover` 的换手倍数（`mult`）、
把 `high_position_zhaban` 的 `gain_pct` 调到 50；**但本次未改阈值，需 owner 定**。

## 回放结论与局限

- **有信息量的（active）**：高位炸板、ST 戴帽、异常换手。三者 1/3/5 日超额全部为负，
  聚类 |t| > 3，方向稳定，适合做持仓风控与追高过滤。
- **方向稳定为正的（watch）**：连板高度首达，1/3/5 日超额 +2.65% / +3.78% / +2.96%，
  聚类 t = 7.97 / 5.68 / 3.23，全部显著；仍标 `watch` 是因为成交可执行性未纳入回放。
- **方向不稳定的（watch）**：ST 摘帽，3d/5d 超额转负（-0.32% / -1.05%）且 t 不显著，
  维持 `watch` 但不再声称方向。
- **无方向性的（watch）**：跌停家数骤增，聚类 t ≈ 1.0，只提示波动放大，不做方向判断。
- **可作升级候选（仍 watch）**：涨停家数骤增，3d/5d 聚类 t 达 2.52 / 2.70，全量样本首次显著为正；
  但触发仅 57 次（8.1% 天数），样本仍薄，建议再观察一段。status 未改。
- **局限（必须写明）**：股票池为当前在市名单（5327 只），**有幸存者偏差**；
  当前在市名单之外的退市/长期停牌股未进入回放。
  回放未考虑交易成本、涨跌停无法成交、停牌，绝对收益不可直接当策略收益。
- **风险：触发频率过高**：`abnormal_turnover` 82.8%、`high_position_zhaban` 88.1% 的天数都触发，
  预警失去「异常」含义，需 owner 决定是否收紧阈值（见上节）。

复现：

```bash
python -m alerts.runner replay --start 2024-01-02 --end 2026-12-04 \
    --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db --format markdown
```

## 待升契约

`contracts/openapi.yaml` v0.3 的 `/alerts` 只有 `summary`，没有参数与响应 schema。
本实现实际返回：

```json
{
  "count": 2,
  "source": "db",                 // db | missing（库不存在时为 missing，count=0）
  "store": "…/data/alerts.sqlite",
  "disclaimer": "研究参考 · 不可执行 · 未回测",
  "alerts": [
    {
      "alert_id": "f59efb4b-…",
      "rule_id": "abnormal_turnover",
      "rule_version": "1.0.0",
      "trade_date": "2026-12-04",
      "symbol": "000536.SZ",       // 市场级规则为 "MARKET"
      "severity": "medium",
      "evidence_key": "turnover_x8",
      "reason": "换手率 17.86%，为前 20 日均值 1.96% 的 9.1 倍",
      "disclaimer": "研究参考 · 不可执行 · 未回测",
      "evidence": {"turnover": 17.86, "baseline_turnover": 1.96, "mult": 9.12, "window": 20},
      "params": {"min_turnover": 15.0, "mult": 8.0, "window": 20}
    }
  ]
}
```

查询参数：`date` / `start` / `end`（YYYY-MM-DD）、`rule_id`、`symbol`、`limit`。
建议升契约时补充：`Alert` schema（上述字段）、`/alerts` 的 query 参数、
`source` 枚举，以及 `severity` 枚举 `info|low|medium|high`。

## CLI

```bash
python -m alerts.runner list                                   # 规则声明
python -m alerts.runner run --date 2026-12-04 --db <quant.db> --out data/alerts.sqlite
python -m alerts.runner replay --start 2024-01-02 --end 2026-12-04 --db <quant.db>
```

`--out` / `--save` 的库默认不入 git：后端默认读 `data/alerts.sqlite`，
后缀 `.sqlite` 已被仓库 `.gitignore` 覆盖。

## 收盘复盘与研究报告（B7 / M5）

报告是**模板版**：确定性模板 + 数据填充，不接任何外部大模型 API，无网络依赖，
在无 API key 的环境可完整生成。内容不含时间戳（时间只进独立的 `generated_at` 列），
同输入重跑逐字节一致。

```bash
# 收盘复盘（涨跌分布 11 档 / 涨停梯队 / 炸板率 / 预警摘要 / 风险提示）
python -m alerts.report_runner build --date 2026-12-04 \
    --db C:/Users/qiaozhilaoge/orca/quant-data/quant.db --out data/reports.sqlite

# 研究报告（当日触发规则归因 + 历史回放超额与按日聚类 t）
python -m alerts.report_runner build --date 2026-12-04 --type research \
    --db <quant.db> --out data/reports.sqlite

python -m alerts.report_runner show --date 2026-12-04 --out data/reports.sqlite
```

口径要点：

- **涨跌分布 11 档**：与 `backend/app/buckets.py` 同口径（左闭右开，无重叠无空隙），
  只统计 `pct_chg` 非 NULL 的样本；报告同时给出 `total` / `sample` / `null_count`，
  `sum_matches_sample` 为自洽检查。一致性由 `tests/backend/test_reports_api.py` 守护。
- **涨停梯队**：来自 `limit_up_pool`（数据源涨停池，只覆盖部分股票）；首板=1、
  二板=2、三板+=≥3，`board_count` 缺失单列。
- **炸板率**：分子=`limit_type='break'` 家数，分母=`limit_type in ('up','break')` 家数；
  另附按价格复算（封板/触板）的对照口径，两者来源不同不可混用。
- **t 值**：研究报告只引用 `alerts/replay.py`（PR #14 合入）的按日聚类 `t_cluster`，
  **不引用 iid t**；回放窗口显式写进报告，便于复算。
- **落库幂等**：`report` 表主键 `(trade_date, report_type)`，同日重跑 upsert 覆盖同一行；
  无数据日也照常落库，`has_data=0` 且正文写明「无数据」原因。
- **无未来函数**：`Dataset.from_sqlite(..., end=trade_date)` 物理裁剪，报告只经
  `MarketContext(as_of=trade_date)` 取数。
