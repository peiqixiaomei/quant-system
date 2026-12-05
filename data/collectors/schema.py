"""契约字段与归一化工具（只读 contracts/，不修改）。

契约来源：
  contracts/data-dictionary.md  —— 字段语义、缺失显示「—」不补 0
  contracts/db-schema.sql       —— 表结构（v0.1 已冻结）

本模块只做「源数据 -> 契约列」的纯函数转换，不发网络请求，便于离线测试。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
import pandas as pd

# ---------------------------------------------------------------- 数据集契约列
# 顺序与 contracts/db-schema.sql 对齐；as_of 由落地器统一写入。
DATASET_COLUMNS: dict[str, list[str]] = {
    "stock_daily": [
        "code", "trade_date",
        "open", "high", "low", "close", "pre_close",
        "volume", "amount", "pct_chg", "turnover", "adj_factor",
        "is_limit_up", "is_limit_down", "is_st",
    ],
    "sector_daily": [
        "sector_code", "sector_name", "trade_date",
        "pct_chg", "amount", "rank", "up_count", "down_count",
    ],
    "fund_flow": [
        "code", "trade_date",
        "main_net_inflow", "super_large", "large", "medium", "small",
    ],
    "lhb_seat": [
        "code", "trade_date", "seat_name", "buy_amount", "sell_amount", "side",
    ],
    "limit_up_pool": [
        "code", "trade_date", "limit_type", "board_count", "first_time", "last_time",
    ],
    # 契约缺口：data-dictionary 列了 stock_fina，但 db-schema.sql 无该表。
    # 采集器可产出，落地器会明确报错，需走契约决策门补表。
    "stock_fina": [
        "code", "report_date", "announce_date", "roe", "revenue_yoy", "profit_yoy",
    ],
}

# 主键（与 db-schema.sql 一致）；lhb_seat 无声明主键，用业务键做质量检查。
PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "stock_daily": ("code", "trade_date"),
    "sector_daily": ("sector_code", "trade_date"),
    "fund_flow": ("code", "trade_date"),
    "limit_up_pool": ("code", "trade_date"),
    "lhb_seat": ("code", "trade_date", "seat_name", "side"),
}

DATE_COLUMN: dict[str, str] = {
    "stock_daily": "trade_date",
    "sector_daily": "trade_date",
    "fund_flow": "trade_date",
    "lhb_seat": "trade_date",
    "limit_up_pool": "trade_date",
    "stock_fina": "report_date",
}

NUMERIC_COLUMNS = {
    "open", "high", "low", "close", "pre_close", "volume", "amount", "pct_chg",
    "turnover", "adj_factor", "main_net_inflow", "super_large", "large", "medium",
    "small", "buy_amount", "sell_amount", "roe", "revenue_yoy", "profit_yoy",
}
INTEGER_COLUMNS = {"volume", "board_count", "rank", "up_count", "down_count"}
BOOL_COLUMNS = {"is_limit_up", "is_limit_down", "is_st"}

# 契约演进新增列：旧采集路径可能不产出，缺失时写 NULL（不报错、不补 0）。
OPTIONAL_COLUMNS = {"is_st"}

# ---------------------------------------------------------------- 代码归一化
_SUFFIX_ALIASES = {"sh": "SH", "ss": "SH", "sz": "SZ", "bj": "BJ"}


def normalize_code(raw) -> str | None:
    """把各种代码写法统一为契约格式：6 位数字 + '.' + 市场后缀（SH/SZ/BJ）。

    支持 sh600000 / 600000.SH / sh.600000 / sz.000001 / bj920000 / 600000(int)。
    无法识别时返回 None（调用方决定丢弃或报错）。
    """
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    text = str(raw).strip()
    if not text:
        return None
    text = text.replace(" ", "")
    if "." in text:
        left, right = text.split(".", 1)
        if right.lower() in _SUFFIX_ALIASES:      # 600000.SH
            digits, suffix = left, _SUFFIX_ALIASES[right.lower()]
        elif left.lower() in _SUFFIX_ALIASES:     # sh.600000
            digits, suffix = right, _SUFFIX_ALIASES[left.lower()]
        else:
            return None
    elif text[:2].lower() in _SUFFIX_ALIASES:     # sh600000
        digits, suffix = text[2:], _SUFFIX_ALIASES[text[:2].lower()]
    else:                                          # 纯数字
        digits, suffix = text, ""
    if not digits.isdigit() or len(digits) != 6:
        return None
    if not suffix:
        suffix = _infer_suffix(digits)
    return f"{digits}.{suffix}"


def _infer_suffix(digits: str) -> str:
    if digits[:3] == "920" or digits[:2] in ("43", "83", "87", "88"):
        return "BJ"
    if digits[0] in ("6", "9"):
        return "SH"
    return "SZ"


def board_of(code: str) -> str:
    """返回板别：main / star / chinext / bj。"""
    digits, suffix = code.split(".")
    if suffix == "BJ":
        return "bj"
    if digits.startswith(("688", "689")):
        return "star"
    if digits.startswith(("300", "301")):
        return "chinext"
    return "main"


# 板别涨跌幅阈值（%）。ST 仅主板收窄到 5%（创业板/科创板 ST 仍 20%）。
BOARD_LIMIT = {"main": 10.0, "star": 20.0, "chinext": 20.0, "bj": 30.0}


def limit_ratio(code: str, name: str | None = None) -> float:
    board = board_of(code)
    if name and "ST" in str(name).upper() and board == "main":
        return 5.0
    return BOARD_LIMIT[board]


def limit_price(pre_close: float, ratio_pct: float) -> float:
    """按交易所四舍五入规则计算涨/跌停价（0.01 元）。"""
    value = Decimal(str(pre_close)) * (Decimal(1) + Decimal(str(ratio_pct)) / Decimal(100))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def is_at_limit(close: float, pre_close: float, ratio_pct: float, up: bool) -> bool:
    """收盘价是否**恰好**等于理论涨/跌停价（容差半个 tick）。

    不能用 `close <= 跌停价` 判断：若板别/ST 判定有误（阈值偏小），会把正常下跌
    误判成跌停。例如 ST 名误用 5% 阈值时，-8.6% 的收盘价会低于 5% 跌停价。
    """
    if close is None or pre_close is None or pre_close <= 0:
        return False
    ratio = ratio_pct if up else -ratio_pct
    target = limit_price(pre_close, ratio)
    return abs(float(close) - target) <= 0.0051


# ---------------------------------------------------------------- 通用清洗
def parse_amount_cn(text) -> float | None:
    """解析「1.71亿 / -8861.90万 / 5.29亿」为元；无法解析返回 None（不补 0）。"""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None
    s = str(text).strip().replace(",", "")
    if not s or s in {"-", "--", "—", "nan", "None"}:
        return None
    unit = 1.0
    if s.endswith("万亿"):
        unit, s = 1e12, s[:-2]
    elif s.endswith("亿"):
        unit, s = 1e8, s[:-1]
    elif s.endswith("万"):
        unit, s = 1e4, s[:-1]
    try:
        return float(s) * unit
    except ValueError:
        return None


def to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _as_float(value) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(out) else out


def finalize(
    df: pd.DataFrame,
    dataset: str,
    date: str,
    *,
    strict: bool = True,
) -> pd.DataFrame:
    """裁剪到契约列、补 trade_date、统一类型；缺失保持 NULL（NaN -> None）。

    strict=True 时缺少必需列直接抛 ValueError，避免静默落错数据。
    """
    columns = DATASET_COLUMNS[dataset]
    date_col = DATE_COLUMN[dataset]
    if df is None or len(df) == 0:
        return empty(dataset)
    missing = [c for c in columns
               if c not in df.columns and c != date_col and c not in OPTIONAL_COLUMNS]
    if missing and strict:
        raise ValueError(f"{dataset} 缺少契约列: {missing}")
    out = pd.DataFrame(index=df.index)
    for col in columns:
        out[col] = df[col] if col in df.columns else None
    date_col = DATE_COLUMN[dataset]
    out[date_col] = date
    for col in columns:
        if col in INTEGER_COLUMNS:
            out[col] = pd.to_numeric(out[col], errors="coerce").astype("Int64")
        elif col in NUMERIC_COLUMNS:
            out[col] = pd.to_numeric(out[col], errors="coerce")
        elif col in BOOL_COLUMNS:
            out[col] = out[col].map(_to_bool_int).astype("Int64")
    return out.reset_index(drop=True)


def _to_bool_int(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, str):
        return 1 if value.strip().lower() in {"1", "true", "yes", "y"} else 0
    return 1 if bool(value) else 0


def empty(dataset: str) -> pd.DataFrame:
    return pd.DataFrame(columns=DATASET_COLUMNS[dataset])

