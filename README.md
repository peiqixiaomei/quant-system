# 量化系统 v0.1（基于观澜 · AI Hub 重构）

专业量化观盘/研究系统，参考原项目 ai-hub 的功能盘全量重建。**研究 + 回测 + 模拟盘**，不接券商实盘。

## 范围与约束
- **开发方式：全新重写（greenfield）**——原项目 ai-hub 仅作**功能/口径/信号公式的只读参考**；**不复用其代码、不共用其数据库、不 import 其模块**，用本仓库新架构从零实现。原项目用来做口径对照回归（golden reference）。
- 市场：A 股，**日频**（不含期货/分钟/加密）。
- 交易：**只做模拟盘**（模拟撮合 + 账户账本），不登录券商账号实盘。
- 时效：信号/预警**收盘后批量**跑，不做盘中轮询。
- 数据：免费源（AkShare / Baostock / Tushare 免费额度 + 东财·腾讯·新浪公开接口 + 交易所/巨潮校验），本地落地 + 多源交叉 + 质量报告。
- 研究口径：缺值显示「—」，不补 0；信号统一标注「研究参考 · 不可执行 · 未回测」，回测通过后方可升级。

## 技术栈
- 后端：Python + FastAPI；行情库 DuckDB（或 SQLite/WAL），业务库 SQLite。
- 回测：自研撮合内核（T+1、涨跌停、费用、滑点、复权），与模拟盘共用。
- 前端：Vue3。
- 契约优先：`contracts/` 为跨仓唯一真源，版本化。

## 里程碑
| 里程碑 | 目标 | 验收 |
| --- | --- | --- |
| M1 地基 | 契约 v0.1 + 数据采集框架 + 行情落地 | 一张日线表可查、口径自洽 |
| M2 信号+回测 | 首批信号 + 回测撮合内核 + walkforward | 信号可回测、结果可复现、无未来函数 |
| M3 模拟盘 | 模拟账户账本 + 组合风控 | 委托/成交/持仓/P·L 自洽 |
| M4 服务+前端 | FastAPI + Vue3 指挥台 | 核心页可用、三档布局 |
| M5 预警+交付 | 收盘后预警 + AI 报告 + CI/部署 | 预警可回放、CI 绿、可回滚 |

## Bot 团队（9 个，见 ARCHITECTURE.md）
架构指挥(B0) · 数据平台(B1) · 策略因子(B2) · 回测引擎(B3) · 组合风控(B4) · 平台后端(B5) · 前端看盘(B6) · 预警报告(B7) · 质量交付(B8)

## 开发

### 装依赖

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
```

依赖清单与版本约束见 `pyproject.toml`（`[project].dependencies` 与 `dev` 可选组）。

### 跑测试

```bash
pytest tests            # 239 个用例，约 8s
pytest tests --cov --cov-report=term-missing
```

### 一键检查

```bash
python -m ruff check .          # 只跑 lint
scripts/check.sh check          # Git Bash / Linux / macOS：ruff + pytest
.\scripts\check.ps1 check       # Windows PowerShell：ruff + pytest
make check                      # 装了 make 时等价
```

`fmt` 用 `ruff format .`（`make fmt` / `scripts/check.ps1 fmt`）。

### CI

`.github/workflows/ci.yml`：push 到 `master`/`main` 与所有 PR 触发，矩阵 Python 3.11 / 3.12，
步骤为 `pip install -e ".[dev]"` → `ruff check .` → `pytest tests --cov --cov-report=term-missing`。

**当前仓库尚未配置 GitHub remote**（`git remote -v` 为空），workflow 文件已就位，
推送到 GitHub 后自动生效。

覆盖率基线与存量 lint 清单见 [`docs/coverage-baseline.md`](docs/coverage-baseline.md)。

## 开发约定
- 一切跨仓接口以 `contracts/` 为准；改契约走决策门并升版本。
- 每个交付附证据：测试通过 / 回测可复现 / 数据口径自洽；无证据不算完成。
- 各 Bot 在各自 worktree 改代码，跨仓只经契约通信；重活派给 DSH 终端 worker 并行。
