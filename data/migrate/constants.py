"""口径常量与映射表（报告与代码共用一份，避免漂移）。"""

# ---- 源库 ----
DEFAULT_SOURCE = r"D:\codefile\Codex\ai-hub\backend\data\app-market.db"

# ---- 目标表 ----
TABLES = ("stock_daily", "limit_up_pool", "fund_flow", "sector_daily", "lhb_seat")

# ---- 涨停池 limit_type 取值（契约 TEXT 自由值，此处定义语义）----
# up    = 收盘涨停（源 kind='zt'）
# down  = 收盘跌停（源 kind='dt'）
# break = 炸板：盘中触及涨停后打开（源 kind='zb'）
# 同一 (code, trade_date) 源可能有多行，按 PRIORITY 取一条，保证契约主键唯一。
LIMIT_TYPE_MAP = {"zt": "up", "dt": "down", "zb": "break"}
LIMIT_TYPE_PRIORITY = {"up": 0, "down": 1, "break": 2}

# ---- 复权口径 ----
# 源库 OHLC 是「已复权序列」，但既非交易所原始价、也非 baostock 前复权（实测差异见报告）。
# 契约 adj_factor 无源可依 → NULL，不臆造。
ADJ_FACTOR_SOURCE = "none"

# ---- as_of 口径 ----
# 统一取 trade_date 15:30:00（A 股收盘 15:00 后 30 分钟，含清算缓冲）。
# 不用源 created_at：limit_up_pool 的 created_at 存在盘中时刻（如 10:48），
# 若当 as_of 会引入未来函数（盘中时点却含收盘封板信息）。
AS_OF_RULE = "trade_date 15:30:00"

# ---- 成交量单位 ----
# 源库：科创板(688/689) volume 单位=股；其余板(60/00/30/301...)单位=手(1 手=100 股)。
# 实测 baostock volume / 源 volume = 100（非科创板）、=1（科创板）。
# 契约 volume 单位=股 → 非科创板乘 100。
VOLUME_LOT_BOARDS_EXCLUDED = ("star",)  # 这些板已是「股」，不乘 100

# ---- 派生字段口径 ----
DERIVED_RULES = {
    "pre_close": "同 code 源序列上一交易日 close；序列首行 NULL（不跨缺口回填、不补 0）",
    "pct_chg": "(close/pre_close-1)*100，保留 4 位；pre_close 缺失或<=0 → NULL",
    "is_limit_up": "有涨停池覆盖的日期取池内 limit_type='up'；否则按板别阈值 + 收盘=最高价派生",
    "is_limit_down": "有涨停池覆盖的日期取池内 limit_type='down'；否则按板别阈值 + 收盘=最低价派生",
    "turnover": "源库无流通股本 → NULL（不补 0）",
    "adj_factor": "源库无因子 → NULL（不臆造）",
    "as_of": AS_OF_RULE,
}
