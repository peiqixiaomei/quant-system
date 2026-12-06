"""backend/app/buckets.py：11 档左闭右开、互斥覆盖、异常兜底。"""
from __future__ import annotations

import pytest

from app.buckets import BUCKETS, classify, histogram


def test_bucket_names_and_order():
    assert [name for name, _, _ in BUCKETS] == [
        "<=-10", "-10~-7", "-7~-5", "-5~-3", "-3~-1", "-1~1",
        "1~3", "3~5", "5~7", "7~10", ">=10",
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (-10.01, "<=-10"),
        (-10.0, "-10~-7"),   # 左闭右开：边界归右档
        (-9.99, "-10~-7"),
        (-7.0, "-7~-5"),
        (-5.0, "-5~-3"),
        (-3.0, "-3~-1"),
        (-1.0, "-1~1"),
        (0.0, "-1~1"),
        (0.99, "-1~1"),
        (1.0, "1~3"),
        (3.0, "3~5"),
        (5.0, "5~7"),
        (7.0, "7~10"),
        (9.99, "7~10"),
        (10.0, ">=10"),
        (10.01, ">=10"),
    ],
)
def test_classify_left_closed_right_open(value, expected):
    assert classify(value) == expected


def test_classify_rejects_nan():
    with pytest.raises(ValueError):
        classify(float("nan"))


def test_histogram_counts_and_total():
    values = [-50.0, -10.0, -9.5, -7.0, -3.0, -1.0, 0.0, 1.0, 3.0, 7.0, 10.0, 50.0]
    counts = histogram(values)
    assert list(counts) == [name for name, _, _ in BUCKETS]
    assert sum(counts.values()) == len(values)
    assert counts["<=-10"] == 1
    assert counts["-10~-7"] == 2   # -10.0 与 -9.5
    assert counts["-1~1"] == 2
    assert counts[">=10"] == 2


def test_histogram_empty():
    counts = histogram([])
    assert sum(counts.values()) == 0
    assert set(counts.values()) == {0}
