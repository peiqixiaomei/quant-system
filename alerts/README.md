# alerts —— 收盘后批量预警引擎

只做**收盘后批量**评估：每个交易日收盘后跑一次，产出预警实例落库，`GET /alerts` 读取。
不做盘中轮询、不做实时推送、不接券商实盘。

- 契约：`contracts/openapi.yaml` v0.3 只定义了 `GET /alerts`（收盘后批量预警结果），
  响应 schema 尚未定义 → 见下文「待升契约」。**本包不改 `contracts/`。**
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
  replay.py        # 历史回放：触发后 1/3/5 日超额收益、t 值、胜率、触发频率
  runner.py        # CLI：list / run / replay
  schema.sql       # 落库表结构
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
幅度：ST 5%，创业板/科创板 20%，北交所 30%，其余 10%。`is_st` 未知时按非 ST。

**幂等。** `alert` 表主键 `(rule_id, trade_date, symbol, evidence_key)`；
`save_day` 先删当日该批规则的旧行再 upsert，因此同一天重跑结果完全一致，
参数收紧导致某些预警消失时也会被清掉。`alert_id` 是
`uuid5(rule_id|trade_date|symbol|evidence_key)`，重跑生成同一 id。
测试 `test_run_day_is_idempotent_in_store`、`test_store_removes_stale_alerts_when_params_change` 覆盖。

## 规则清单（7 条）

回放区间 2024-01-02 ~ 2026-12-04（708 个交易日，日均 795 只股票，831 只股票池）。
收益口径：复权收盘（close × adj_factor）从 T 日收盘到 T+n 日收盘；
超额 = 个股收益 − 同期全市场等权平均收益。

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

1. **高位炸板**：封单被砸开说明接力资金撤退，在已涨 40% 的位置出现往往是短线见顶的第一手证据。
   回放：1/3/5 日超额 **-1.5% / -2.5% / -3.1%**（t = -7.0 / -6.5 / -5.9）。
2. **连板高度首达**：连板高度是情绪温度计，高度打开后题材扩散概率上升。
   回放：触发当日收盘到次日收盘超额 +2.5%（t=4.7）；但**次日开盘买入后超额消失**
   （T+1 开盘买 3 日超额 +0.4%，t=0.37），故标 `watch`，只作情绪观察与持仓管理。
3. **ST 戴帽**：涨跌幅从 10% 缩到 5%，被动指数/机构资金强制退出。
   回放：超额 **-3.9% / -8.0% / -8.2%**（t = -9.4 / -7.4 / -5.1），全套里最稳的负面信号。
4. **ST 摘帽**：恢复 10% 涨跌幅，理论利好。回放：+1.1% / +2.9% / +2.0%，
   t = 1.2 / 1.6 / 1.1，**不显著**，样本仅 57 次 → 保留但标 `watch`。
5. **异常换手**：筹码在极短时间大规模换手，通常是派发/接力失败。
   回放：超额 **-1.7% / -3.2% / -5.1%**（t = -4.6 / -4.6 / -6.6）。
6. **跌停家数骤增**：恐慌扩散的直接度量，用于降仓与收紧止损。
   回放：指数方向超额 **+0.05% / -0.01% / -0.13%（t≈0，无方向性）**，
   但触发后次日平均振幅 2.53% vs 基线 2.07% → 定位为波动/风险提示，`watch`。
7. **涨停家数骤增**：赚钱效应扩散。回放：3 日超额 +0.53%（t=1.32），方向偏正但不显著，`watch`。

## 触发频率（708 个交易日）

| 规则 | 触发天数 | 占比 | 触发条数 | 活跃日均条数 | 每天都触发 |
|---|---:|---:|---:|---:|---|
| abnormal_turnover | 273 | 38.6% | 356 | 1.30 | 否 |
| high_position_zhaban | 406 | 57.3% | 841 | 2.07 | 否 |
| limit_down_surge | 78 | 11.0% | 78 | 1.00 | 否 |
| limit_up_surge | 85 | 12.0% | 85 | 1.00 | 否 |
| st_designation | 37 | 5.2% | 75 | 2.03 | 否 |
| st_removal | 47 | 6.6% | 57 | 1.21 | 否 |
| streak_height_first | 145 | 20.5% | 174 | 1.20 | 否 |

没有「每天都触发」的规则。`high_position_zhaban` 触发率 57% 偏高（牛市段炸板多），
但回放超额显著，故保留；若嫌噪音，可把 `gain_pct` 调到 50（触发率降到 44%，
超额 -1.7%/-3.0%/-3.5%）。

## 回放结论与局限

- **有信息量的（active）**：高位炸板、ST 戴帽、异常换手。三者 1/3/5 日超额全部为负、
  |t| > 4，方向稳定，适合做持仓风控与追高过滤。
- **方向对但不显著的（watch）**：ST 摘帽、涨停家数骤增、连板高度首达（仅持有到次日收盘有效）。
- **无方向性的（watch）**：跌停家数骤增，只提示波动放大，不做方向判断。
- **样本限制（必须写明）**：当前 `stock_daily` 约 770~800 只（全量回填中），
  不是全市场 5000+ 只。横截面均值有偏、涨跌停家数偏低，**结论在数据补齐后需重跑**。
  另外 `limit_up_pool` 只覆盖部分股票，故所有涨停判定改用价格复算。
- 回放未考虑交易成本、涨跌停无法成交、停牌，绝对收益不可直接当策略收益。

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
