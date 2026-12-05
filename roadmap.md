# 首批 Task DAG（M1 地基 → M2 信号+回测）

> B0 用 Orca orchestration 建 Run，按此 DAG task-create / worker-start。可并行项并行，依赖项串行。

## M1 地基（先跑通数据到一张表）
- **T1 契约冻结**（B0）：确认 data-dictionary / signal-spec / openapi / db-schema v0.1，打 tag `contracts-v0.1`。
- **T2 数据采集框架**（B1）：AkShare/Baostock 接入封装 + 落地器 + 质量报告骨架。
  - 依赖：T1
- **T3 行情落地**（B1）：stock_daily + limit_up_pool + fund_flow + sector_daily 落地，涨跌分布口径自洽。
  - 依赖：T2
- **T4 后端骨架**（B5）：FastAPI 起 `/health` `/market/daily` `/market/breadth`，接 DuckDB。
  - 依赖：T1（与 T3 并行）

## M2 信号 + 回测
- **T5 信号框架**（B2）：signal-spec 落地，实现 `longtou_shouyin`、`yiyang_chuansixian` 两个信号（draft）。
  - 依赖：T3
- **T6 回测撮合内核**（B3）：T+1/涨跌停/费用/滑点/复权 + walkforward + 绩效指标 + 防未来函数测试。
  - 依赖：T3
- **T7 信号回测**（B3）：把 T5 两个信号跑 walkforward，出可复现报告，通过后升 `backtested`。
  - 依赖：T5, T6
- **T8 前端骨架**（B6）：Vue3 指挥台 + 行情/信号两屏，消费 T4/T5 API。
  - 依赖：T4

## M3 模拟盘（后续）
- **T9 模拟账户账本**（B4）：委托/成交/持仓/P·L，共用 T6 撮合。
- **T10 组合风控**（B4）：仓位/回撤/止损阈值 + 决策门。

## M4-M5（后续）
- 预警批量(B7)、AI 报告(B7)、CI/回归/部署(B8)。

## 验收总则
- 每任务规格自包含：目标 / 可改文件 / 约束 / 证据。
- 证据：测试通过 + 口径自洽 + （回测类）可复现无未来函数。
- 契约变更必须 B0 批准并升版本。
