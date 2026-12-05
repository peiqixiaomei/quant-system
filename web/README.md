# quant-web · 量化终端前端

Vue3 + Vite + TypeScript，**只消费后端 API，不直连数据库，不做业务计算**。
设计系统与页面说明见 `docs/frontend.md`。

## 启动

```bash
# 1) 后端（另开终端）
cd backend
QUANT_SOURCE_DB="C:/Users/qiaozhilaoge/orca/quant-data/quant.db" \
  python -m uvicorn app.main:app --port 8000

# 2) 前端
cd web
npm install
npm run dev            # http://127.0.0.1:5173
```

dev 代理：`/api/*` → `http://127.0.0.1:8000/*`（`vite.config.ts`）。
端口被占用时用环境变量覆盖，不改代码：

```bash
VITE_API_TARGET=http://127.0.0.1:8010 npm run dev -- --port 5175
```

脚本：

```bash
npm run build    # vue-tsc 类型检查 + vite build（产物 dist/，不入 git）
npm test         # Vitest
```

## 页面

| 路由 | 页面 | 数据来源 |
| --- | --- | --- |
| `/` | 指挥台：KPI、11 档分布、数据健康、信号定义清单 | `/health`、`/market/breadth`、`/signals` |
| `/market` | 行情：代码查询、K 线 + 成交量、日线明细 | `/market/daily` |
| `/signals` | 信号清单 + 单信号试跑 | `/signals`、`/signals/{id}/run` |
| `/paper` | 模拟盘：账户/持仓/委托/成交 | `/paper/accounts/{id}/orders` |

- 指挥台日期默认「昨日」，无数据走空态提示换交易日。
- 涨跌 11 档划分由后端 `backend/app/buckets.py` 计算，前端只按顺序展示与求和。
- 信号全部带「研究参考 · 不可执行 · 未回测」，`draft` 徽标常显。

## 三态

`src/composables/useAsync.ts`：`loading` / `error` / 空态（后端 404 映射为
`success + notFound`，不算错误）。渲染由 `LoadingState` / `ErrorState` / `EmptyState` 负责。

## 目录

```
web/src/
├─ design/            # tokens.css / tokens.ts / format.ts / theme.ts
├─ components/ui/     # Panel / DataTable / Badge / Stat / Chart / 三态
├─ api/               # types.ts（契约） / client.ts（请求层）
├─ composables/       # useAsync
├─ utils/             # code.ts（代码补后缀）
└─ views/             # Dashboard / Market / Signals / Paper
```

## 主题

深色/浅色两套，顶栏按钮切换；默认跟随系统，手动切换写 `localStorage['quant-theme']`。
