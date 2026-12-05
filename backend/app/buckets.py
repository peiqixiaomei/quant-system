"""涨跌分布 11 档：区间左闭右开、无重叠无空隙，合计 = 样本数。

边界与 T4 现有实现一致：`<=-10` 实为 (-inf, -10)，`>=10` 实为 [10, +inf)。
"""

# (name, lo, hi)  ->  lo <= v < hi；lo/hi 为 None 表示无界
BUCKETS: list[tuple[str, float | None, float | None]] = [
    ("<=-10", None, -10),
    ("-10~-7", -10, -7),
    ("-7~-5", -7, -5),
    ("-5~-3", -5, -3),
    ("-3~-1", -3, -1),
    ("-1~1", -1, 1),
    ("1~3", 1, 3),
    ("3~5", 3, 5),
    ("5~7", 5, 7),
    ("7~10", 7, 10),
    (">=10", 10, None),
]


def classify(v: float) -> str:
    """返回 v 所属档位名。11 档互斥且覆盖全部实数。"""
    for name, lo, hi in BUCKETS:
        if (lo is None or v >= lo) and (hi is None or v < hi):
            return name
    raise ValueError(f"pct_chg {v!r} 未落入任何档位")  # 理论上不可达


def histogram(values: list[float]) -> dict[str, int]:
    out = {name: 0 for name, _, _ in BUCKETS}
    for v in values:
        out[classify(v)] += 1
    return out
