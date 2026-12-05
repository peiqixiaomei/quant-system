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

> **M2 完成状态（2026-12-05，tag `m2-signals-backtest`）**：T5/T6/T7/T8 全部合入 master，另补 T9（canonical 归口库组装）与 T10（后端 `/signals`、`/signals/{id}/run`）。
> - T7 结论：两信号在 2023-07~2026-12 walkforward 上全部跑输等权基准（longtou min_streak=3 H=5 年化 -44.59% vs 基准 +25.88%），与「一阳穿四线不成立」的原文档一致。**status 保持 draft，不升 backtested。**
> - T7 用的是 T3 旧库（4,206,402 行 / 5,327 只，旧复权序列），报告已声明结论不具统计意义。**B-1 回填完成后必须用 canonical 库重跑。**
> - 已知口径缺口（均已在 `contracts/data-dictionary.md` G1~G10 记录）：turnover 全 NULL、无 ST/行业映射 → yiyang 少两道排雷、longtou 的 `scope=sector` 降级为 `market`。

## M3 模拟盘（后续）
- **T9 模拟账户账本**（B4）：委托/成交/持仓/P·L，共用 T6 撮合。
- **T10 组合风控**（B4）：仓位/回撤/止损阈值 + 决策门。

## M4-M5（后续）
- 预警批量(B7)、AI 报告(B7)、CI/回归/部署(B8)。

## 已知积压（M2 期间后台推进）
- **B-1 全量历史行情回填**：Baostock 服务端限流（错误码 10002007，连续 3–4 次查询后静默挂起，需数分钟冷却），单股 8–36s，全量 5,327 只预估 15–30 小时。M1 以 92 只子集收口（链路与口径已验证：600000 2024-01-02 close=5.9002416 与 Baostock 前复权一致、as_of 全覆盖、11 档自洽）。
  - 执行方式：`python -m data.backfill.backfill --resume --throttle <秒>` 分批续跑，断点续跑幂等。
  - AkShare 前复权（`stock_zh_a_hist`）在本机被网络策略拦截（push2his.eastmoney.com），**Baostock 是当前唯一可用全区间前复权源**。
  - 详见 `data/docs/baostock-backfill-report.md`。

## 验收总则
- 每任务规格自包含：目标 / 可改文件 / 约束 / 证据。
- 证据：测试通过 + 口径自洽 + （回测类）可复现无未来函数。
- 契约变更必须 B0 批准并升版本。
