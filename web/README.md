# quant-web · 前端看盘（T8 / B6）

Vue3 + Vite + TypeScript 指挥台骨架，**只消费后端 API，不直连数据库，不做业务计算**。

## 启动

```bash
# 1) 后端（另开终端；本项目 backend 目录）
cd backend
# PowerShell: $env:QUANT_SOURCE_DB="C:/Users/qiaozhilaoge/orca/quant-data/quant.db"
QUANT_SOURCE_DB="C:/Users/qiaozhilaoge/orca/quant-data/quant.db" \
  python -m uvicorn app.main:app --port 8000

# 2) 前端
cd web
npm install
npm run dev            # http://127.0.0.1:5173
```

dev 代理：`/api/*` → `http://127.0.0.1:8000/*`（`vite.config.ts`）。
后端端口被占用时用环境变量覆盖，不改代码：

```bash
VITE_API_TARGET=http://127.0.0.1:8010 npm run dev
```

其他脚本：

```bash
npm run build    # vue-tsc 类型检查 + vite build（产物 dist/，不入 git）
npm test         # Vitest：请求层单测
```

## 页面

| 路由 | 页面 | 数据来源 |
| --- | --- | --- |
| `/` | 指挥台：数据健康、今日信号数、涨跌分布 11 档柱状图 | `/health`、`/signals`、`/market/breadth` |
| `/market` | 行情：代码查询、收盘价 SVG 走势、日线明细表 | `/market/daily` |
| `/signals` | 信号列表：每条显示 `disclaimer` 与 `status` 徽标 | `/signals` |

- 指挥台日期默认取「昨天」（收盘后批量口径），可手动改选交易日。
- 涨跌 11 档的档位划分由后端计算（`backend/app/buckets.py`），前端只按顺序展示。
- 信号页全部内容带「研究参考 · 不可执行 · 未回测」，`draft` 徽标常显，不渲染为可执行建议。

## 三态处理

`src/composables/useAsync.ts` 统一封装：

- `loading`：显示「加载中」
- `error`：显示错误信息与接口路径
- 空数据：后端对无数据返回 **HTTP 404**（契约行为），前端将其映射为 `success + notFound`，渲染空态而非报错。

## 目录

```
web/
├─ index.html
├─ vite.config.ts          # dev 代理 /api -> 后端；VITE_API_TARGET 可覆盖
├─ src/
│  ├─ main.ts / router.ts / App.vue / styles.css
│  ├─ api/
│  │  ├─ types.ts          # 对齐 contracts/openapi.yaml v0.1
│  │  └─ client.ts         # 类型化请求层（超时、ApiError）
│  ├─ composables/useAsync.ts
│  ├─ components/          # StateBlock（三态）、SignalBadge
│  └─ views/               # Dashboard / Market / Signals
└─ src/api/client.spec.ts  # Vitest
```

## 已知限制

1. **`/signals` 后端未实现**：`contracts/openapi.yaml` 已声明，但 `backend/app/main.py` 目前只有 `/health`、`/market/daily`、`/market/breadth`。前端在收到 404 时，用 `contracts/signal-spec.md` 的首批信号清单做**静态占位**，页面顶部明确标注「接口尚未在后端实现，非运行结果」。后端补齐后无需改前端即可展示真实数据。
2. 图表为手写 SVG 折线，无缩放/十字光标/K 线蜡烛，仅满足「简单走势」验收项。
3. 未接入鉴权、无国际化、无移动端专门适配（布局为响应式网格）。
4. 本机 8000/5173 端口可能被其他项目（ai-hub）占用，需用 `VITE_API_TARGET` 或 `--port` 规避。
