# 信号规范 v0.4（B2 维护）

## 信号 schema
每个信号必须声明：
```yaml
id: string                 # 唯一，如 longtou_shouyin
name: string
version: semver
inputs:                    # 依赖的数据集与字段
  - dataset: stock_daily
    fields: [close, pct_chg, volume, is_limit_up]
params:                    # 参数与默认值、取值范围
  N: {type: int, default: 3, min: 1, max: 10}
as_of_rule: string         # 只使用 as-of 时点可得数据，禁止未来信息
output:
  direction: "-1|0|1"      # 空/中性/多
  score: float             # 0..1 打分（可选）
  reason: string           # 命中说明，可追溯
sample_gate: int           # 最小样本门槛
disclaimer: "研究参考 · 不可执行 · 未回测"   # 回测通过前固定
status: draft|backtested|retired
```

## 首批信号清单（对齐原项目）
| id | 名称 | 要点 | 状态 |
| --- | --- | --- | --- |
| longtou_shouyin | 龙头首阴 | 连板龙头首个阴线/放量 | draft |
| bottom_six | 底部六阶 | 底部结构六阶段 | draft |
| yiyang_chuansixian | 一阳穿四线 | 单阳穿多均线 | draft |
| xunlong | 寻龙主图 | 通达信公式移植 | draft |
| rotation_five | 轮动主线五维 | 板块轮动五维打分 | draft |

## 规则
- 参数显式、可复现；同一输入必须产出同一输出。
- 只用 `as_of <= trade_date` 的数据。
- 未回测信号强制 `disclaimer`，前端不得展示为可执行。
- 信号升级（draft→backtested）需附 walkforward 回测报告。

## v0.4 补充：声明与接口的分层

信号声明（`describe()`）有 9 个字段，`GET /signals` 只返回其中 6 个。这是**有意的**，
不是遗漏：

| 字段 | `describe()` | `GET /signals` | 说明 |
| --- | --- | --- | --- |
| `id` / `name` / `version` / `params` / `status` / `disclaimer` | ✓ | ✓ | 列表页消费 |
| `inputs` / `as_of_rule` / `output` / `sample_gate` | ✓ | ✗ | 属声明自检信息，列表接口不返回 |

契约 `openapi.yaml` 的 `Signal` schema 只声明接口实际返回的 6 个字段。
**消费方不得假设列表接口有 `inputs`/`as_of_rule`/`output`/`sample_gate`**；
需要这些信息时读 `signals/registry.py` 的 `describe()` 或单独接口（尚未提供）。

`params` 的结构（`ParamSpec`）是前端的参数表单来源：`type` / `default` / `min` / `max` /
`choices`。前端按 spec 渲染控件，不硬编码任何信号的参数名——新增信号不需要改前端。
