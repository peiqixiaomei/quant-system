# backend（T4 竖切）

```powershell
cd backend
python -m uvicorn app:app --reload --port 8000
# 或用默认 SQLite：data/quant.db 自动建表+种子
```

接口：
- `GET /health`
- `GET /market/daily?code=600000.SH`
- `GET /market/breadth?date=2026-12-04`（11 档，`sum_matches_sample=true` 表示口径自洽）
