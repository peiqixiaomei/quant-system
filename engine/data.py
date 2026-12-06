"""行情读取与防前视闸门。

设计：
- `DataStore` 一次性把回测区间的日线读进内存（只读 SQLite），并在载入时校验
  每行 `as_of` 的日期不晚于 `trade_date`；违反即 `FutureDataError`。
- `DataAccess` 绑定一个决策时点 `as_of`，任何读取 `trade_date > as_of` 的请求
  都直接抛 `FutureDataError`。撮合与信号只能拿到这个对象，拿不到原始连接。

价格口径：`stock_daily` 的 OHLC 已是前复权（Baostock adjustflag=2）。
`adj_factor` 仅用于校验（qfq / adj_factor ≈ 原始价，且 pre_close 在 qfq 空间连续）。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from data.security_map import PRICE_FIELDS, canonical_symbol, is_valid_row, rescale_factor


class FutureDataError(RuntimeError):
    """读取了决策时点之后的数据（未来函数）。"""


@dataclass(frozen=True, slots=True)
class Bar:
    code: str
    trade_date: str
    open: float
    high: float | None
    low: float | None
    close: float | None
    pre_close: float | None
    volume: float | None
    amount: float | None
    pct_chg: float | None
    turnover: float | None
    adj_factor: float | None
    is_limit_up: bool
    is_limit_down: bool
    as_of: str


@dataclass
class DataStore:
    bars: dict[tuple[str, str], Bar] = field(default_factory=dict)
    dates_by_code: dict[str, list[str]] = field(default_factory=dict)
    dates: tuple[str, ...] = ()

    # ---------------------------------------------------------------- 载入
    @classmethod
    def from_db(cls, db_path: str | Path, start: str | None = None,
                end: str | None = None) -> "DataStore":
        path = Path(db_path)
        if not path.exists():
            raise FileNotFoundError(f"db not found: {path}")
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            sql = (
                "SELECT code, trade_date, open, high, low, close, pre_close, volume,"
                " amount, pct_chg, turnover, adj_factor, is_limit_up, is_limit_down, as_of"
                " FROM stock_daily WHERE open IS NOT NULL AND close IS NOT NULL"
            )
            args: list[str] = []
            if start:
                sql += " AND trade_date >= ?"
                args.append(start)
            if end:
                sql += " AND trade_date <= ?"
                args.append(end)
            sql += " ORDER BY code, trade_date"
            rows = conn.execute(sql, tuple(args)).fetchall()
        finally:
            conn.close()
        return cls.from_rows(rows)

    @classmethod
    def from_rows(cls, rows) -> "DataStore":
        bars: dict[tuple[str, str], Bar] = {}
        by_code: dict[str, list[str]] = {}
        for r in rows:
            d = dict(r)
            code = str(d["code"])
            trade_date = str(d["trade_date"])[:10]
            # item 74 方案③：换代码映射到新代码，丢弃切换日前的镜像行/切换日后的旧代码行，
            # 使 302132.SZ 在内存里是一条连续序列（历史来自 300114.SZ）。
            if not is_valid_row(code, trade_date):
                continue
            # 拼接复权对齐：旧段价格与 adj_factor 同乘 k，否则切换日凭空跳空。
            scale = rescale_factor(code, trade_date)
            if scale != 1.0:
                for col in PRICE_FIELDS:
                    if d.get(col) is not None:
                        d[col] = float(d[col]) * scale
                if d.get("adj_factor") is not None:
                    d["adj_factor"] = float(d["adj_factor"]) * scale
            code = canonical_symbol(code)
            as_of = str(d["as_of"])
            if as_of[:10] > trade_date:
                raise FutureDataError(
                    f"stock_daily row as_of={as_of} > trade_date={trade_date} "
                    f"(code={code})：数据在当日收盘后才可得，不能用于该日决策"
                )
            bar = Bar(
                code=code, trade_date=trade_date,
                open=float(d["open"]), high=_f(d.get("high")), low=_f(d.get("low")),
                close=float(d["close"]), pre_close=_f(d.get("pre_close")),
                volume=_f(d.get("volume")), amount=_f(d.get("amount")),
                pct_chg=_f(d.get("pct_chg")), turnover=_f(d.get("turnover")),
                adj_factor=_f(d.get("adj_factor")),
                is_limit_up=bool(d.get("is_limit_up")),
                is_limit_down=bool(d.get("is_limit_down")),
                as_of=as_of,
            )
            bars[(code, trade_date)] = bar
            by_code.setdefault(code, []).append(trade_date)
        for dates in by_code.values():
            dates.sort()
        all_dates = tuple(sorted({d for _, d in bars}))
        return cls(bars=bars, dates_by_code=by_code, dates=all_dates)

    # ---------------------------------------------------------------- 校验
    def validate_adj_factor(self, code: str, price_atol: float = 0.0051) -> None:
        """校验复权因子与 qfq 价格自洽（stock_daily 已是前复权）。

        三条：
        1. qfq 序列连续：`pre_close_t == close_{t-1}`（除权日已被因子重述吸收）；
        2. 原始价可还原：`close_t / adj_factor_t` 是 0.01 元整数倍（交易所最小报价）；
        3. 因子口径：adj_factor 随时间单调不减（前复权基准为最新日）。
        缺 adj_factor 的行跳过第 2、3 条（M1 迁移段因子为 NULL，不臆造）。
        """
        dates = self.dates_by_code.get(code, [])
        prev: Bar | None = None
        prev_factor: float | None = None
        for d in dates:
            bar = self.bars[(code, d)]
            if prev is not None and prev.pre_close is not None and bar.pre_close is not None:
                if abs(prev.close - bar.pre_close) > price_atol:
                    raise ValueError(
                        f"adj_factor 校验失败 {code} {d}: pre_close={bar.pre_close} "
                        f"!= 前一日 close={prev.close}（qfq 序列不连续）"
                    )
            if bar.adj_factor:
                raw = bar.close / bar.adj_factor
                cents = round(raw * 100)
                if abs(raw * 100 - cents) > 1e-4:      # 实测浮点残差 ~3e-11
                    raise ValueError(
                        f"adj_factor 校验失败 {code} {d}: close/adj={raw:.6f} 非 0.01 整数倍"
                    )
                if prev_factor is not None and bar.adj_factor < prev_factor - 1e-9:
                    raise ValueError(
                        f"adj_factor 校验失败 {code} {d}: 因子下降 "
                        f"{prev_factor} -> {bar.adj_factor}"
                    )
                prev_factor = bar.adj_factor
            prev = bar

    # ---------------------------------------------------------------- 访问
    def access(self, as_of: str) -> "DataAccess":
        return DataAccess(self, str(as_of)[:10])

    def bar(self, code: str, date: str) -> Bar | None:
        return self.bars.get((code, str(date)[:10]))

    def codes(self) -> list[str]:
        return sorted(self.dates_by_code)

    def version(self) -> dict:
        """数据版本指纹：行数、代码数、日期范围 + 内容 sha256。

        回测可复现的前提是数据一致；把版本写进结果，才能判断两次跑的是不是同一份数据。
        """
        import hashlib
        h = hashlib.sha256()
        for key in sorted(self.bars):
            b = self.bars[key]
            h.update(
                f"{b.code}|{b.trade_date}|{b.open:.8f}|{b.close:.8f}|"
                f"{b.pre_close if b.pre_close is not None else ''}|"
                f"{b.adj_factor if b.adj_factor is not None else ''}\n".encode()
            )
        return {
            "rows": len(self.bars),
            "codes": len(self.dates_by_code),
            "first_date": self.dates[0] if self.dates else None,
            "last_date": self.dates[-1] if self.dates else None,
            "sha256": h.hexdigest(),
        }

    def last_date(self, code: str) -> str | None:
        ds = self.dates_by_code.get(code)
        return ds[-1] if ds else None


@dataclass(frozen=True)
class DataAccess:
    """绑定决策时点的只读视图。as_of 之后的数据一律不可见。"""

    store: DataStore
    as_of: str

    def get(self, code: str, date: str) -> Bar | None:
        date = str(date)[:10]
        if date > self.as_of:
            raise FutureDataError(
                f"拒绝读取未来数据: 请求 {code} {date}，决策时点 {self.as_of}"
            )
        return self.store.bar(code, date)

    def get_open(self, code: str, date: str) -> Bar | None:
        """开盘时点视图：只暴露开盘前已知字段，close/high/low 置 None。

        撮合在 T+1 开盘执行，此时当日收盘价尚未产生。即使 DataAccess 的
        as_of 已推进到当日（因为同一对象也给收盘后信号使用），撮合层也只能
        拿到开盘价，从源头杜绝「用当日收盘价撮合」。
        """
        bar = self.get(code, date)
        if bar is None:
            return None
        return Bar(
            code=bar.code, trade_date=bar.trade_date, open=bar.open,
            high=None, low=None, close=None,      # 收盘信息开盘时不可知
            pre_close=bar.pre_close, volume=bar.volume, amount=bar.amount,
            pct_chg=None, turnover=None, adj_factor=bar.adj_factor,
            # 收盘派生的涨跌停标记也属于未来信息，开盘视图一律不暴露
            is_limit_up=False, is_limit_down=False,
            as_of=bar.as_of,
        )

    def history(self, code: str, date: str, lookback: int) -> list[Bar]:
        """截至 date（含）最近 lookback 根 K 线，按日期升序。"""
        date = str(date)[:10]
        if date > self.as_of:
            raise FutureDataError(f"拒绝读取未来数据: {code} {date} > {self.as_of}")
        ds = self.store.dates_by_code.get(code, [])
        upto = [d for d in ds if d <= date]
        return [self.store.bars[(code, d)] for d in upto[-lookback:]] if lookback > 0 else []

    def visible_codes(self, date: str) -> list[str]:
        date = str(date)[:10]
        if date > self.as_of:
            raise FutureDataError(f"拒绝读取未来数据: {date} > {self.as_of}")
        return [c for c in self.store.codes() if self.store.bar(c, date) is not None]

    def last_bar_before(self, code: str, date: str) -> Bar | None:
        """date 当日或之前最近一根 K 线（停牌日回退到最近可得价）。"""
        date = str(date)[:10]
        if date > self.as_of:
            raise FutureDataError(f"拒绝读取未来数据: {code} {date} > {self.as_of}")
        ds = self.store.dates_by_code.get(code, [])
        prior = [d for d in ds if d <= date]
        return self.store.bars[(code, prior[-1])] if prior else None


def _f(v) -> float | None:
    return None if v is None else float(v)
