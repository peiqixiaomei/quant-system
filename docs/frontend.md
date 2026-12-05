# 前端设计系统与页面（web/）

实现位于 `web/`，启动方式见 `web/README.md`。

## 边界

- 只消费 `contracts/openapi.yaml` 声明的 API；不直连数据库，不在前端做业务计算
  （涨跌分档、信号判定、回测指标一律由后端给）。
- 信号展示强制携带「研究参考 · 不可执行 · 未回测」与 `status` 徽标；`draft` 不渲染成可执行建议。
- 前端不修改 `contracts/**`、`backend/**`。

## 涨跌配色结论

**A 股习惯：红涨绿跌，保留并固化为语义 token。**

- `--color-up`（深 `#e05b5b` / 浅 `#c93636`）= 上涨，红色
- `--color-down`（深 `#3fa86a` / 浅 `#1f7a4d`）= 下跌，绿色
- `--color-flat`（深 `#8b93a5` / 浅 `#6b7280`）= 平盘/±1% 内档，灰色
- 错误/危险独立为 `--color-danger`（深 `#ff4d6d` / 浅 `#c81e3a`），与涨跌色解耦。
  旧 `.state.error` 借用 `--up` 的写法已移除。
- 浅色主题的涨红/跌绿重新取值，不复用深色值（深色 `#e05b5b` 在白底仅 3.1:1，不达标）。

## 设计 token

唯一来源 `web/src/design/tokens.css`，`web/src/design/tokens.ts` 是供 TS/测试引用的镜像。

| token | 深色 | 浅色 | 用途 |
| --- | --- | --- | --- |
| `--color-bg` | `#0b0d12` | `#f5f6f8` | 页面底色 |
| `--color-bg-elevated` | `#11141b` | `#ffffff` | 顶栏/tooltip 浮层 |
| `--color-panel` | `#141820` | `#ffffff` | 面板 |
| `--color-panel-2` | `#1b202b` | `#f0f2f5` | 表头/输入框 |
| `--color-line` | `#262c39` | `#dfe3ea` | 主边框 |
| `--color-line-soft` | `#1e2430` | `#eaeef4` | 表格行分隔 |
| `--color-text` | `#e8eaf0` | `#1a1d24` | 正文（≥16:1） |
| `--color-text-dim` | `#9aa3b4` | `#5a6270` | 次要文本（≥6:1） |
| `--color-text-mute` | `#7d8595` | `#656d7a` | 提示/单位（≥4.5:1） |
| `--color-accent` | `#4f8cff` | `#2f6feb` | 主色/链接 |
| `--color-accent-soft` | `rgba(79,140,255,.14)` | `rgba(47,111,235,.10)` | 选中底 |
| `--color-up` | `#e05b5b` | `#c93636` | 涨（红） |
| `--color-down` | `#3fa86a` | `#1f7a4d` | 跌（绿） |
| `--color-flat` | `#8b93a5` | `#6b7280` | 平 |
| `--color-warn` | `#d9a441` | `#9a6b00` | 警告/免责声明 |
| `--color-danger` | `#ff4d6d` | `#c81e3a` | 错误/危险 |
| `--color-success` | `#2ea043` | `#1a7f37` | 正常 |
| `--color-info` | `#56b6c2` | `#0b6e7a` | 信息 |

字号阶 `11/12/13/14/16/20/26/34`；间距 `2/4/8/12/16/24/32`；圆角 `4/6/8/12`；
阴影 `sm/md/lg`（深色弱化，靠边框分层）；z-index `base 0 / sticky 10 / dropdown 100 /
overlay 200 / modal 300 / toast 400`；面板内边距 12–16px，表格行高 28–32px。

数字一律 `font-variant-numeric: tabular-nums`（`.num` / `DataTable` 数字列）。

对比度实测（`--color-text`/`--color-up`/`--color-down`/`--color-warn`/`--color-danger`
在各自背景上）均 ≥ 4.5:1，见本文件末尾「对比度核验」。

## 双主题

- `html[data-theme="dark"|"light"]` 切换；默认跟随 `prefers-color-scheme`，
  用户手动切换后写 `localStorage['quant-theme']`。
- 顶栏右侧主题切换按钮。

## 组件（`web/src/components/ui/`）

| 组件 | 职责 |
| --- | --- |
| `Panel.vue` | 标题 + 右上操作槽 + 内容槽，`dense` 收紧内边距 |
| `DataTable.vue` | 列定义驱动；数字列右对齐 + tabular-nums；`tone:'up-down'` 涨跌着色；表头 sticky；`max-height` 滚动；空态插槽 |
| `Badge.vue` | 语义 variant：draft/backtested/retired/success/warn/danger/info/neutral |
| `Stat.vue` | 大数字 + 标签 + 单位 + 变化值（带符号与涨跌色） |
| `Chart.vue` | 纯 SVG，`candle`（K 线 + 成交量副图）/ `bar`（11 档分布）/ `line`；坐标轴/网格/tooltip 用 token 色 |
| `EmptyState.vue` / `LoadingState.vue` / `ErrorState.vue` | 三态，替代旧 `StateBlock`；`useAsync` 的 404 = 空态语义保留 |

`Chart.vue` 不引图表库，构建产物 JS 137.55 kB（gzip 51.19 kB）。

## 数字格式（`web/src/design/format.ts`）

`fmtMoney` / `fmtPct` / `fmtSigned` / `fmtVolume` / `fmtInt` / `tone`。
铁律：缺失显示「—」，绝不显示 0 / NaN / null / undefined。页面实际调用，无重复实现。

## 页面

| 路由 | 页面 | 数据来源 |
| --- | --- | --- |
| `/` | 指挥台：默认日期取库内最新交易日；KPI（样本/上涨家数/下跌家数/平盘家数用后端真实计数，±1% 内/涨幅≥10%/跌幅≤-10% 用 11 档 buckets）、11 档柱状图 + 合计校验、数据健康、信号定义清单 | `/market/latest-trade-date`、`/health`、`/market/breadth`、`/signals` |
| `/market` | 行情：代码查询（纯数字补 `.SH/.SZ/.BJ`）、K 线 + 成交量、分页（100/250/500/全量）、指标条、日线明细 | `/market/daily` |
| `/signals` | 信号清单（id/name/status/version/params/disclaimer）+ 单信号试跑（按 params spec 动态表单 → POST run → status/count/命中/meta.reason） | `/signals`、`/signals/{id}/run` |
| `/paper` | 模拟盘：账户现金、盈亏（cash/market_value/realized/unrealized/total_assets/total_return）、持仓、委托流水、成交 | `/paper/accounts/{id}/orders`、`/paper/accounts/{id}/pnl` |
| `/reports` | 报告：已落库报告列表（可按 `report_type` 过滤）+ 详情（markdown 原样、content 折叠展示） | `/reports`、`/reports/{date}` |

### 指挥台 KPI 语义

KPI 用两套口径，都对，但语义不同，不能互相替代：

- **真实涨跌家数**（后端 `up_count` / `down_count` / `flat_count`，口径 `pct_chg >0 / <0 / =0`）：
  「上涨家数」「下跌家数」「平盘家数」直接读这三个字段，覆盖全部个股，
  含 `0 < pct < 1` 与 `-1 < pct < 0`，不是档位合计。
- **档位语义**（11 档 `buckets`）：「±1% 内」= `-1~1` 档，是 `-1% ≤ 涨跌幅 < 1%`，不是平盘；
  「涨幅≥10% / 跌幅≤-10%」= 边界档，含非涨跌停个股。柱状图完全按 `buckets` 渲染。

自洽断言：`up_count + down_count + flat_count === sample`，且 11 档合计 `=== sample`。
`null_count`（`pct_chg IS NULL`）不计入 `sample`。前端拿到不自洽的响应时 `console.warn`，
三个计数 KPI 显示「—」，不静默显示错数。

### 代码补全规则

`/market/daily` 要求带交易所后缀。纯数字输入按首位补：`6/9 → .SH`，`0/2/3 → .SZ`，
`4/8 → .BJ`；已带后缀原样大写。

### 信号页约束

- `GET /signals` 实际只返回 `id/name/status/version/params/disclaimer`，
  页面只渲染这些字段；不渲染也不伪造 `as_of_rule/output/sample_gate`。
- 试跑 `reason` 原样完整展示（换行、不截断、不美化）。
- `status != ok`（如 `no_data`）或命中 0 时，必须显式展示 `meta.reason`，不当空列表。

### 指挥台默认日期

打开页面先取 `GET /market/latest-trade-date`，用 `trade_date` 作默认日期：

- `has_data=false`（`trade_date` 为 null）→ 展示「行情库暂无数据」空态，**不发** breadth 请求；
- `is_closed=false` → 顶栏标注「当日未收盘」，数据本身不变；
- 用户手动改日期以用户选择为准（重新请求 breadth）。

### 行情分页

`/market/daily` 用 `limit`/`offset` 分页，默认 `limit=100`；「全量」= 不传 limit（响应 `limit=null`）。
总条数用响应 `total`，当前页用 `count`/`limit`/`offset`。换代码时 offset 归零。

### 模拟盘约束

- 盈亏全部来自 `GET /paper/accounts/{id}/pnl`，前端只格式化，不做估算。
- `date` 为估值日，留空不传（后端取最新交易日）；已查询过账户时改日期立即重算。
- `missing_closes` 非空时在页面上明示「这些持仓缺收盘价，按成本估值」并列出代码。
- 盈亏正负按红涨绿跌着色（`tone`），`total_return` 按百分比格式化（`fmtPct(v*100)`）。
- 503（行情库无可用数据）→ 空态，文案照后端语义，不编造数字。
- 委托表按契约 v0.8 分列展示 `order_date`（决策日，永不改写）与 `fill_date`（成交日，
  pending/rejected 为 null），不再使用 v0.7 之前的 `trade_date`。

### 报告页约束

- 只读已落库报告，不重算；`markdown` 原样展示，`content` 折叠为 JSON 原样展示。
- `count=0` 且 `source=missing` 是空态不是错误，展示后端 `disclaimer`。
- 同日可能有多份报告（daily_review + research），列表行 key 用 `trade_date:report_type` 复合键；
  详情展示该日全部报告，被点击的那份置顶并标「已选中」。
- 页面固定展示「研究参考 · 不可执行 · 未回测」。

## 响应式

≥1920 三栏（KPI 一行 7 列）、1440 两栏、1280 两栏收紧、<1024 单栏；顶栏窄屏换行。

### 验证方式（截图不入库）

UI 一改就过期，截图不提交。人工比对步骤：

```bash
# 后端（8010 避开 8000 占用；业务库指向临时目录，别写仓库 data/）
cd backend
QUANT_SOURCE_DB=C:/Users/qiaozhilaoge/orca/quant-data/quant.db \
QUANT_BUSINESS_DB=<临时目录>/paper.db \
QUANT_REPORTS_DB=<临时目录>/reports.sqlite \
  python -m uvicorn app.main:app --port 8010

# 前端
cd web
VITE_API_TARGET=http://127.0.0.1:8010 npm run dev -- --port 5175
```

用 Playwright 无头 chromium 打开 `http://localhost:5175`，按 1440 / 1280 / 1920 三档宽度、
深/浅两套主题各截一版，逐页人工比对信息层级与对比度。模拟盘需先往**临时**业务库写入
演示账户：`python -m paper.demo --market-db <quant.db> --business-db <临时>/paper.db`。

## 对比度核验（WCAG AA，正文 ≥ 4.5:1）

| 组合 | 深色 | 浅色 |
| --- | --- | --- |
| text / bg | 16.16 | 16.87 |
| text-dim / bg | 7.66 | 6.15 |
| text-mute / bg | 5.24 | 5.22 |
| up / panel | 4.92 | 5.17 |
| down / panel | 5.94 | 5.32 |
| warn / panel | 7.90 | 4.69 |
| danger / panel | 5.53 | 5.67 |
| accent / panel | 5.53 | 4.57 |
