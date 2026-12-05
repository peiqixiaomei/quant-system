# 前端看盘（B6 / T8）

实现位于 `web/`，启动与页面说明见 `web/README.md`。

## 边界

- 只消费 `contracts/openapi.yaml` 声明的 API；不直连数据库，不在前端做涨跌分档等业务计算。
- 信号展示强制携带 `disclaimer`（「研究参考 · 不可执行 · 未回测」）与 `status` 徽标；`draft` 不得呈现为可执行建议。
- 前端不修改 `contracts/**`、`backend/**`。

## 与后端契约的当前差异

| 契约路径 | 后端实现 | 前端行为 |
| --- | --- | --- |
| `GET /health` | ✅ | 指挥台数据健康卡片 |
| `GET /market/breadth` | ✅ | 11 档柱状图 |
| `GET /market/daily` | ✅ | 行情页走势 + 明细表 |
| `GET /signals` | ❌ 未实现（404） | 契约静态清单占位 + 显式标注「接口尚未就绪」 |

无数据（404）统一映射为空态，不视为错误。
