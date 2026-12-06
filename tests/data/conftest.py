"""tests/data 公共夹具：离线，不发网络请求。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from data.pipeline.landing import connect, ensure_schema


@pytest.fixture()
def con(tmp_path: Path) -> sqlite3.Connection:
    db = tmp_path / "test.db"
    conn = connect(db)
    ensure_schema(conn)
    yield conn
    conn.close()


@pytest.fixture()
def raw_spot() -> pd.DataFrame:
    """新浪 stock_zh_a_spot 的真实列形态（14 列，中文表头）。"""
    columns = ["代码", "名称", "最新价", "涨跌额", "涨跌幅", "买入", "卖出",
               "昨收", "今开", "最高", "最低", "成交量", "成交额", "时间戳"]
    rows = [
        ["sh600000", "浦发银行", 10.41, 0.06, 0.58, 10.41, 10.42, 10.35, 10.40,
         10.44, 10.15, 78101866, 804847062.61, "15:00:00"],
        ["sz000001", "平安银行", 12.19, 0.09, 0.744, 12.19, 12.20, 12.10, 12.09,
         12.20, 11.92, 153325541, 1849946977.45, "15:00:00"],
        ["sz000002", "万科A", 2.87, 0.10, 3.61, 2.87, 2.88, 2.77, 2.78,
         2.88, 2.76, 1000000, 2870000.0, "15:00:00"],
        ["bj920000", "安徽凤凰", 9.61, -0.54, -5.32, 9.61, 9.69, 10.15, 10.08,
         10.27, 9.61, 521062, 5165127.0, "15:00:00"],
        ["sh600001", "停牌股", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, "15:00:00"],
    ]
    return pd.DataFrame(rows, columns=columns)


@pytest.fixture()
def raw_zt_pool() -> pd.DataFrame:
    return pd.DataFrame([
        [1, "000555", "神州信息", 9.97, 11.8, 208107290, 1.15e10, 1.15e10, 1.81, 2.51e8,
         "092500", "092500", 0, "6/3", 2, "IT服务Ⅱ"],
    ], columns=["序号", "代码", "名称", "涨跌幅", "最新价", "成交额", "流通市值",
                "总市值", "换手率", "封板资金", "首次封板时间", "最后封板时间",
                "炸板次数", "涨停统计", "连板数", "所属行业"])


@pytest.fixture()
def raw_zb_pool() -> pd.DataFrame:
    return pd.DataFrame([
        [1, "002104", "恒宝股份", 8.02, 10.23, 10.42, 1.51e9, 6.2e9, 7.2e9, 24.08, 0.0,
         "092500", 4, "2/1", 4.43, "通信设备"],
    ], columns=["序号", "代码", "名称", "涨跌幅", "最新价", "涨停价", "成交额",
                "流通市值", "总市值", "换手率", "涨速", "首次封板时间", "炸板次数",
                "涨停统计", "振幅", "所属行业"])
