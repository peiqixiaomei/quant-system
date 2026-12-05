# backend（T4 竖切 + T10 信号接口 · B5）

接口：`GET /health`、`GET /market/daily`、`GET /market/breadth`、
`GET /signals`、`POST /signals/{id}/run`。
契约：`contracts/openapi.yaml`；表结构：`contracts/db-schema.sql`。

## 结构

```
backend/
  app/
    __init__.py   # from .main import app
    main.py       # FastAPI + 五个路由
    db.py         # 存储层：DuckDB 优先，回退 SQLite；threading.local 连接
    buckets.py    # 11 档边界（左闭右开，合计=样本数）
    signals_api.py# 信号接口适配：读 signals.registry + 复用 signals.runner 取数
  selfcheck.py    # 自检（无 pytest 也能跑）
  requirements.txt
```

## 存储选择

1. 优先 DuckDB：目标库默认 `data/quant.duckdb`（可用 `QUANT_DB` 覆盖）。
2. 源库默认 `data/quant.db`（SQLite，可用 `QUANT_SOURCE_DB` 覆盖）；存在则只读
   `ATTACH (TYPE sqlite, READ_ONLY)` 同步。`stock_daily` 每次启动增量补；`limit_up_pool`/
   `fund_flow`/`sector_daily`/`lhb_seat` 仅在目标表为空时整表灌入。不破坏源库。
3. 未安装 DuckDB → 自动回退 SQLite，直接用源库；启动日志会打印选中的 backend。
4. 目标库无数据且无源库 → 写入 8 行最小种子，响应 `source: "seed"`。

`QUANT_DB` 以 `.db/.sqlite` 结尾时按 SQLite 源库处理。

运行时生成的 `quant.duckdb` 不入库（见 `backend/.gitignore`），首次启动自动从源库同步。

响应中的 `backend`（`duckdb|sqlite`）与 `source`（`db|seed`）标明当前口径；
`/health.tables` 给出五张行情表各自行数，便于确认同步结果。

## 信号接口的取数口径

`/signals` 直接读进程内 `signals.registry`（不硬编码清单），`disclaimer` 固定为
`研究参考 · 不可执行 · 未回测`。

`/signals/{id}/run` 用 `signals.view.open_view` + `Signal.run`，与
`python -m signals.runner` **同一实现**；取数走 `QUANT_SOURCE_DB` 指向的 canonical
SQLite 库（`signals.view` 只接受 sqlite3），DuckDB 目标库不参与信号计算。
`QUANT_AUX_DB`（可选）提供 ST/行业补口，等价于 runner 的 `--aux-db`。
库内缺所需数据（如 `limit_up_pool` 为空）时返回 200 + 空 `results` +
`status=no_data` / `meta.reason`，不返回 500。

## 启动

```powershell
cd backend
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

## curl 示例

```bash
# 健康检查：{status, db, backend, stock_daily_rows, source}
curl "http://127.0.0.1:8000/health"

# 日线：无数据返回 404
curl "http://127.0.0.1:8000/market/daily?code=600000.SH"
curl "http://127.0.0.1:8000/market/daily?code=600000.SH&start=2026-12-01&end=2026-12-31"

# 涨跌分布：11 档，sum_matches_sample 由实算得出
curl "http://127.0.0.1:8000/market/breadth?date=2026-12-04"

# 信号列表：返回 Signal[]（id/name/status/version/params/disclaimer）
curl "http://127.0.0.1:8000/signals"

# 运行信号：date 必填，params 可选覆盖默认参数
curl -X POST "http://127.0.0.1:8000/signals/longtou_shouyin/run" \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-12-04"}'

# 覆盖参数（scope=sector 需行业映射；无 aux 库时降级为 market）
curl -X POST "http://127.0.0.1:8000/signals/longtou_shouyin/run" \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-12-04","params":{"scope":"all"}}'
```

运行信号前建议指定 canonical 库与可选补口库：

```powershell
$env:QUANT_SOURCE_DB="C:/Users/qiaozhilaoge/orca/quant-data/quant.db"
$env:QUANT_AUX_DB="D:/codefile/Codex/ai-hub/backend/data/app-market.db"  # 可选，提供 ST/行业
```

## 自检

```powershell
cd backend
python selfcheck.py
```

校验 11 档边界（左闭右开、无重叠无空隙）、三接口 200、无数据 404、
`sum(buckets) == sample` 且 `sum_matches_sample == true`；并校验 `/signals` 两条
draft + disclaimer、`/signals/{id}/run` 字段齐全（未知信号 404 / 未知参数 422）。
设置 `QUANT_SOURCE_DB` 后自检会跑真实数据；未设置且无源库时该步接受 503。
