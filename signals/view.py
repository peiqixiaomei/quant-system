"""只读数据视图：所有查询都带 ``trade_date <= as_of`` 的硬约束。

数据来源：``--db`` 或 ``QUANT_DB`` 指向的行情库（SQLite，只读打开）。
契约字段见 ``contracts/data-dictionary.md`` v0.1。

防未来函数三重保证：
1. SQL 层每个查询都拼 ``trade_date <= ?``（as_of）；
2. 返回前 ``guard_as_of`` 再逐行校验；
3. 信号 ``run`` 要求 ``view.as_of == trade_date``。
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from data.security_map import (
    alias_codes,
    canonical_symbol,
    rescale_factor,
    valid_row_sql,
)
from signals.auxdata import Aux, load_aux
from signals.base import AsOfViolation, Bar, DataUnavailable, LimitUpRow, guard_as_of

# 只读连接不建表、不写库；URI mode=ro 防止误写。
_READ_ONLY_URI = "file:{path}?mode=ro"

_BAR_COLS = (
    "code, trade_date, open, high, low, close, pre_close, volume, "
    "pct_chg, turnover, is_limit_up, is_limit_down"
)


def connect_ro(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.exists():
        raise DataUnavailable(f"数据库不存在: {path}")
    conn = sqlite3.connect(_READ_ONLY_URI.format(path=path.as_posix()), uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


class MarketView:
    """单个 as-of 时点的只读视图。"""

    def __init__(
        self,
        conn: sqlite3.Connection,
        as_of: str,
        aux: Aux | None = None,
    ) -> None:
        self.conn = conn
        self.as_of = as_of
        self.aux = aux or Aux()
        self._calendar: list[str] | None = None

    @property
    def st_codes(self) -> set[str]:
        return self.aux.st_codes

    @property
    def st_source(self) -> str:
        return self.aux.st_source

    # ------------------------------------------------------------ 交易日历
    def calendar(self) -> list[str]:
        """截至 as_of 的全部交易日（升序）。"""
        if self._calendar is None:
            self._calendar = [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT trade_date FROM stock_daily "
                    "WHERE trade_date <= ? ORDER BY trade_date",
                    (self.as_of,),
                )
            ]
        return self._calendar

    def trading_days_before(self, date: str, n: int) -> list[str]:
        """``date`` 之前的 n 个交易日（升序，不含 date）。"""
        cal = [d for d in self.calendar() if d < date]
        return cal[-n:] if n > 0 else []

    def is_trading_day(self, date: str) -> bool:
        return date in set(self.calendar())

    def has_daily(self, date: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM stock_daily WHERE trade_date=? LIMIT 1", (date,)
        ).fetchone() is not None

    # ------------------------------------------------------------ 日线
    def _mapped(self, r: sqlite3.Row) -> Bar:
        """换代码映射 + 拼接复权对齐；行过滤已在 SQL 侧用同一份映射表完成。

        旧段（``300114.SZ`` 切换日前）价格乘 ``k`` 重标到新代码的复权基准，
        否则拼接点会出现 ``close_new/close_old-1`` 的虚假跳空。
        """
        bar = self._bar(r)
        code = canonical_symbol(r["code"])
        k = rescale_factor(r["code"], r["trade_date"])
        if k == 1.0:
            return replace(bar, code=code)

        def _scaled(value: float | None) -> float | None:
            return value if value is None else value * k

        return replace(
            bar,
            code=code,
            open=_scaled(bar.open),
            high=_scaled(bar.high),
            low=_scaled(bar.low),
            close=_scaled(bar.close),
            pre_close=_scaled(bar.pre_close),
        )

    def bars(self, code: str, end: str | None = None, limit: int | None = None) -> list[Bar]:
        """某股截至 end（默认 as_of）的日线，升序。

        ``302132.SZ`` 是换代码后的连续序列：切换日前取 ``300114.SZ`` 的行；
        ``300114.SZ`` 不再作为独立代码出现。
        """
        end = end or self.as_of
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        clause, cparams = valid_row_sql()
        aliases = alias_codes(code)
        sql = (
            f"SELECT {_BAR_COLS} FROM stock_daily "
            f"WHERE code IN ({', '.join('?' for _ in aliases)}) "
            f"AND trade_date<=? AND {clause} ORDER BY trade_date DESC"
        )
        args: list = [*aliases, end, *cparams]
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        rows = [self._mapped(r) for r in self.conn.execute(sql, args)]
        rows.reverse()
        guard_as_of(rows, self.as_of, f"bars({code})")
        return rows

    def bars_window(self, start: str, end: str) -> dict[str, list[Bar]]:
        """区间内全部个股日线，按映射后的 code 分组（升序）。"""
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        clause, cparams = valid_row_sql()
        out: dict[str, list[Bar]] = {}
        for r in self.conn.execute(
            f"SELECT {_BAR_COLS} FROM stock_daily "
            f"WHERE trade_date BETWEEN ? AND ? AND {clause} "
            "ORDER BY trade_date, code",
            (start, end, *cparams),
        ):
            bar = self._mapped(r)
            # 换代码两段（切换日前/后）合并到同一个 key，不能后覆盖前。
            out.setdefault(bar.code, []).append(bar)
        for code in out:
            guard_as_of(out[code], self.as_of, f"bars_window({code})")
        return out

    def bars_on(self, date: str) -> list[Bar]:
        if date > self.as_of:
            raise ValueError(f"date={date} 越过 as_of={self.as_of}")
        clause, cparams = valid_row_sql()
        rows = [
            self._mapped(r)
            for r in self.conn.execute(
                f"SELECT {_BAR_COLS} FROM stock_daily "
                f"WHERE trade_date=? AND {clause} ORDER BY code",
                (date, *cparams),
            )
        ]
        guard_as_of(rows, self.as_of, f"bars_on({date})")
        return rows

    def bar_counts(self, end: str | None = None) -> dict[str, int]:
        """全市场截至 end 的日线根数（上市天数代理判据）。

        换代码的两段计数并入同一新代码，切换日前的镜像行不计。
        """
        end = end or self.as_of
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        clause, cparams = valid_row_sql()
        out: dict[str, int] = {}
        for code, n in self.conn.execute(
            f"SELECT code, COUNT(*) FROM stock_daily "
            f"WHERE trade_date<=? AND {clause} GROUP BY code",
            (end, *cparams),
        ):
            key = canonical_symbol(code)
            out[key] = out.get(key, 0) + int(n)
        return out

    def bar_count(self, code: str, end: str | None = None) -> int:
        """该股截至 end 的日线根数（上市天数代理判据）。"""
        end = end or self.as_of
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        clause, cparams = valid_row_sql()
        aliases = alias_codes(code)
        row = self.conn.execute(
            f"SELECT COUNT(*) FROM stock_daily "
            f"WHERE code IN ({', '.join('?' for _ in aliases)}) "
            f"AND trade_date<=? AND {clause}",
            (*aliases, end, *cparams),
        ).fetchone()
        return int(row[0])

    # ------------------------------------------------------------ 涨停池
    def limit_up_rows(self, start: str, end: str | None = None) -> list[LimitUpRow]:
        """区间内 ``limit_type='up'`` 的涨停池行。"""
        end = end or self.as_of
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        rows = [
            LimitUpRow(r["code"], r["trade_date"], r["board_count"])
            for r in self.conn.execute(
                "SELECT code, trade_date, board_count FROM limit_up_pool "
                "WHERE limit_type='up' AND trade_date BETWEEN ? AND ? "
                "ORDER BY trade_date, code",
                (start, end),
            )
        ]
        guard_as_of(rows, self.as_of, "limit_up_rows")
        return rows

    def max_board_on(self, date: str) -> int | None:
        """全市场某日最高连板数；池无数据返回 None。"""
        if date > self.as_of:
            raise ValueError(f"date={date} 越过 as_of={self.as_of}")
        row = self.conn.execute(
            "SELECT MAX(board_count) FROM limit_up_pool "
            "WHERE limit_type='up' AND trade_date=?",
            (date,),
        ).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def limit_up_dates(self, start: str, end: str | None = None) -> set[str]:
        """区间内涨停池（``limit_type='up'``）有数据的交易日。"""
        end = end or self.as_of
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        return {
            r[0]
            for r in self.conn.execute(
                "SELECT DISTINCT trade_date FROM limit_up_pool "
                "WHERE limit_type='up' AND trade_date BETWEEN ? AND ?",
                (start, end),
            )
        }

    # ------------------------------------------------------------ 资金流
    def fund_flow_window(self, start: str, end: str | None = None) -> dict[str, dict[str, float]]:
        """区间内个股主力净流入 ``{code: {trade_date: main_net_inflow}}``。

        供 ``rotation_five`` 计算板块资金承接；只读、``trade_date <= as_of``，
        表不存在或字段缺失时返回空 dict（信号侧按「资金不可用」降级）。
        """
        end = end or self.as_of
        if end > self.as_of:
            raise ValueError(f"end={end} 越过 as_of={self.as_of}")
        if not has_table(self.conn, "fund_flow"):
            return {}
        out: dict[str, dict[str, float]] = {}
        for r in self.conn.execute(
            "SELECT code, trade_date, main_net_inflow FROM fund_flow "
            "WHERE trade_date BETWEEN ? AND ? AND main_net_inflow IS NOT NULL",
            (start, end),
        ):
            if r["trade_date"] > self.as_of:
                raise AsOfViolation(
                    f"fund_flow 含未来数据 {r['trade_date']} > as_of {self.as_of}"
                )
            code = canonical_symbol(r["code"])
            out.setdefault(code, {})[str(r["trade_date"])] = float(r["main_net_inflow"])
        return out

    # ------------------------------------------------------------ 其它
    def is_st(self, code: str, date: str | None = None) -> bool | None:
        """ST 判定：``date`` 当日历史标记优先（``stock_daily.is_st``），
        无历史时降级快照；两者都没有返回 None（未知）。"""
        if not self.aux.has_st:
            return None
        return self.aux.is_st(code, date if date is not None else self.as_of)

    def industry_of(self, code: str) -> str | None:
        """行业代码；无行业数据源时返回 None。"""
        if not self.aux.has_industry:
            return None
        return self.aux.industry.get(code.split(".")[0])

    @staticmethod
    def _bar(r: sqlite3.Row) -> Bar:
        return Bar(
            code=r["code"],
            trade_date=r["trade_date"],
            open=r["open"],
            high=r["high"],
            low=r["low"],
            close=r["close"],
            pre_close=r["pre_close"],
            volume=r["volume"],
            pct_chg=r["pct_chg"],
            turnover=r["turnover"],
            is_limit_up=None if r["is_limit_up"] is None else bool(r["is_limit_up"]),
            is_limit_down=None if r["is_limit_down"] is None else bool(r["is_limit_down"]),
        )


def open_view(
    db_path: str | Path,
    as_of: str,
    aux_db: str | Path | None = None,
    aux: Aux | None = None,
) -> MarketView:
    """便捷入口：只读连接 + 自动探测 ST / 行业。"""
    conn = connect_ro(db_path)
    return MarketView(conn, as_of, aux if aux is not None else load_aux(conn, aux_db))
