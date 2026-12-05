# backend（T4 竖切 · B5）

三个接口：`GET /health`、`GET /market/daily`、`GET /market/breadth`。
契约：`contracts/openapi.yaml`；表结构：`contracts/db-schema.sql`。

## 结构

```
backend/
  app/
    __init__.py   # from .main import app
    main.py       # FastAPI + 三路由
    db.py         # 存储层：DuckDB 优先，回退 SQLite；threading.local 连接
    buckets.py    # 11 档边界（左闭右开，合计=样本数）
  selfcheck.py    # 自检（无 pytest 也能跑）
  requirements.txt
```

## 存储选择

1. 优先 DuckDB：目标库默认 `data/quant.duckdb`（可用 `QUANT_DB` 覆盖）。
2. 源库默认 `data/quant.db`（SQLite，可用 `QUANT_SOURCE_DB` 覆盖）；存在则只读
   `ATTACH (TYPE sqlite, READ_ONLY)` 同步 `stock_daily`，不破坏源库。
3. 未安装 DuckDB → 自动回退 SQLite，直接用源库；启动日志会打印选中的 backend。
4. 目标库无数据且无源库 → 写入 8 行最小种子，响应 `source: "seed"`。

`QUANT_DB` 以 `.db/.sqlite` 结尾时按 SQLite 源库处理。

运行时生成的 `quant.duckdb` 不入库（见 `backend/.gitignore`），首次启动自动从源库同步。

响应中的 `backend`（`duckdb|sqlite`）与 `source`（`db|seed`）标明当前口径。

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
```

## 自检

```powershell
cd backend
python selfcheck.py
```

校验 11 档边界（左闭右开、无重叠无空隙）、三接口 200、无数据 404、
`sum(buckets) == sample` 且 `sum_matches_sample == true`。
