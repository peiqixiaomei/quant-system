"""Baostock 适配层（前复权口径，契约语义的正确来源）。

Baostock 是长连接 socket 协议，实测两个坑（均已在此封装）：
1. 连接默认无超时，偶发服务端不回包会永久挂起 -> login 后统一 `settimeout`。
2. 连接中途失效后，后续 query 全部挂起 -> 单次查询超时/异常即重登重试。

覆盖数据集：
| dataset     | Baostock 接口                              | 说明 |
| ----------- | ------------------------------------------ | ---- |
| stock_daily | query_history_k_data_plus(adjustflag=2)    | 前复权 OHLC |
|             |                                            | 含 preclose/volume/amount/turn/pctChg |
| calendar    | query_trade_dates                           | 交易日历（非契约数据集） |

财务（stock_fina）未接入：契约 db-schema.sql 无此表，且 Baostock 财务接口按单股
查询，全市场批量成本过高；由 AkShare 的 stock_yjbb_em 批量产出。

Baostock 不支持北交所（返回「股票代码未标识sh或sz」），bj 代码直接跳过。
"""
from __future__ import annotations

import logging
import socket
import threading

import pandas as pd

from . import schema
from .base import (
    BaseCollector,
    CollectorConfig,
    CollectorError,
    DataContractError,
    DatasetUnsupported,
    NotTradingDay,
    SourceUnavailable,
    _normalize_date,
)

log = logging.getLogger("data.collectors.baostock")

_DAILY_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,"
    "turn,pctChg,tradestatus,isST"
)


class BaostockCollector(BaseCollector):
    name = "baostock"
    # stock_fina 未纳入：契约无表，且 Baostock 财务接口按单股查询，批量成本高。
    supported = frozenset({"stock_daily"})

    def __init__(
        self,
        config: CollectorConfig | None = None,
        *,
        socket_timeout: float = 20.0,
        universe_codes: list[str] | None = None,
    ):
        super().__init__(config or CollectorConfig(retries=2, min_interval=0.05))
        self.socket_timeout = socket_timeout
        # 可选：外部注入股票池（如已落库的 AkShare 快照），避免 query_all_stock 反复超时
        self._universe_codes = universe_codes
        self._bs = None
        self._lock = threading.Lock()
        self._logged_in = False

    # ------------------------------------------------------------- 会话管理
    @property
    def bs(self):
        if self._bs is None:
            try:
                import baostock as bs
            except ImportError as exc:  # pragma: no cover
                raise SourceUnavailable("未安装 baostock，请 pip install baostock") from exc
            self._bs = bs
        return self._bs

    def _login(self) -> None:
        # baostock 在 Windows 下偶发挂起，统一设置默认超时兜底
        socket.setdefaulttimeout(self.socket_timeout)
        result = self.bs.login()
        if getattr(result, "error_code", "1") != "0":
            raise SourceUnavailable(f"baostock 登录失败: {getattr(result, 'error_msg', '')}")
        # login 建立的是长连接，需要单独给这个 socket 设超时
        try:
            import baostock.common.context as ctx
            if getattr(ctx, "default_socket", None) is not None:
                ctx.default_socket.settimeout(self.socket_timeout)
        except Exception:  # pragma: no cover - 内部实现变化时降级
            pass
        self._logged_in = True

    def _logout(self) -> None:
        if self._bs is None:
            return
        try:
            self.bs.logout()
        except Exception:  # pragma: no cover
            pass
        self._logged_in = False

    def _ensure_login(self) -> None:
        if not self._logged_in:
            self._login()

    def _reset(self) -> None:
        self._logout()
        self._login()

    def close(self) -> None:
        self._logout()

    # ------------------------------------------------------------- 通用查询
    def _rows(self, factory, *, label: str) -> list[list[str]]:
        """执行一次 baostock 查询并取全部行；超时/断连自动重登重试一次。"""
        last: Exception | None = None
        for attempt in range(2):
            with self._lock:
                self._ensure_login()
                try:
                    self.limiter.wait()  # 逐次查询限速（fetch 级只挡一次）
                    rs = factory()
                    code = str(getattr(rs, "error_code", "1"))
                    if code not in ("0",):
                        msg = getattr(rs, "error_msg", "")
                        if code.startswith("10002") or code == "10001001":
                            # 10002xxx 网络类错误 + 10001001 未登录（连接已死），都重连重试
                            raise ConnectionError(f"baostock 错误 {code}: {msg}")
                        raise DataContractError(f"{label} 返回错误 {code}: {msg}")
                    rows = []
                    while rs.next():
                        rows.append(rs.get_row_data())
                    return rows
                except (socket.timeout, TimeoutError, OSError, ConnectionError) as exc:
                    last = exc
                    log.warning(
                        "baostock %s 超时/断连，重连重试 (%d/2): %s", label, attempt + 1, exc
                    )
                    try:
                        self._reset()
                    except Exception as rexc:  # noqa: BLE001
                        raise SourceUnavailable(f"baostock 重连失败: {rexc}") from rexc
                except CollectorError:
                    raise
                except Exception as exc:  # 库内部异常
                    msg = str(exc)
                    if "timed out" in msg.lower() or "10060" in msg:
                        last = exc
                        log.warning("baostock %s 超时，重连重试: %s", label, msg[:80])
                        try:
                            self._reset()
                        except Exception as rexc:  # noqa: BLE001
                            raise SourceUnavailable(f"baostock 重连失败: {rexc}") from rexc
                        continue
                    raise DataContractError(f"{label} 失败: {msg[:160]}") from exc
        raise SourceUnavailable(f"{label} 重试后仍失败: {last}")

    # ------------------------------------------------------------- 分发
    def _fetch(self, dataset: str, date: str) -> pd.DataFrame:
        if dataset == "stock_daily":
            return self._stock_daily(date)
        raise DatasetUnsupported(f"baostock 不支持 {dataset}")

    # ------------------------------------------------------------- 交易日历
    def trade_dates(self, start: str, end: str) -> list[str]:
        rows = self._rows(
            lambda: self.bs.query_trade_dates(start_date=start, end_date=end),
            label=f"trade_dates:{start}:{end}",
        )
        return [r[0] for r in rows if r[1] == "1"]

    def is_trade_date(self, date: str) -> bool:
        d = _normalize_date(date)
        return d in self.trade_dates(d, d)

    # ------------------------------------------------------------- 股票池
    def universe(self, date: str) -> list[tuple[str, str, bool]]:
        """返回 [(code, name, is_st)]；仅沪深（baostock 无北交所）。"""
        if self._universe_codes is not None:
            return [(c, None, False) for c in self._universe_codes
                    if not c.endswith(".BJ")]
        d = _normalize_date(date)
        rows = self._rows(lambda: self.bs.query_all_stock(day=d), label=f"all_stock:{d}")
        out = []
        for code, _trade_status, name in (r[:3] for r in rows):
            # 只保留 A 股个股：沪市 60/68，深市 00/30；排除指数、基金、债券
            if not code.startswith(("sh.60", "sh.68", "sz.00", "sz.30")):
                continue
            normalized = schema.normalize_code(code)
            if normalized is None:
                continue
            out.append((normalized, name, "ST" in str(name).upper()))
        return out

    # ------------------------------------------------------------- 全区间（回填用）
    def history_range(
        self, code: str, start: str, end: str, *, adjustflag: str = "2"
    ) -> list[list[str]]:
        """单股一次拉全区间日线（前复权默认）。回填按股循环调用，比逐日快。

        返回 Baostock 原始行（字段顺序同 `_DAILY_FIELDS`）。停牌行也返回，
        由调用方按 tradestatus 决定是否落库（保持与单日采集口径一致）。
        """
        return self._rows(
            lambda: self.bs.query_history_k_data_plus(
                _bs_code(code), _DAILY_FIELDS,
                start_date=start, end_date=end, frequency="d", adjustflag=adjustflag,
            ),
            label=f"history:{code}:{start}:{end}",
        )

    def adjust_events(self, code: str, start: str, end: str) -> list[list[str]]:
        """单股复权因子事件表。列：code, dividOperateDate, foreAdjustFactor,
        backAdjustFactor, adjustFactor。

        foreAdjustFactor 精确等于同日 qfq/raw（实测 6 位小数吻合），据此可推导任意交易日的
        adj_factor，无需再拉一遍不复权序列。
        """
        return self._rows(
            lambda: self.bs.query_adjust_factor(
                code=_bs_code(code), start_date=start, end_date=end,
            ),
            label=f"adjust:{code}:{start}:{end}",
        )

    def st_flags(self, code: str, start: str, end: str) -> list[list[str]]:
        """单股逐日 ST 标记（轻量：只取 date,tradestatus,isST）。

        回填补 ``is_st`` 列专用：不拉价格，避免复权基准随新除权事件漂移，
        因此重采结果与库中其它字段天然无冲突。返回列：date, tradestatus, isST。
        """
        return self._rows(
            lambda: self.bs.query_history_k_data_plus(
                _bs_code(code), "date,tradestatus,isST",
                start_date=start, end_date=end, frequency="d", adjustflag="2",
            ),
            label=f"st:{code}:{start}:{end}",
        )

    # ------------------------------------------------------------- 日线
    def _stock_daily(self, date: str) -> pd.DataFrame:
        d = _normalize_date(date)
        # 先确认是交易日；非交易日 baostock 返回空，这里显式区分
        if not self.is_trade_date(d):
            raise NotTradingDay(f"{d} 非交易日")
        universe = self.universe(d)
        if not universe:
            return schema.empty("stock_daily")
        rows: list[dict] = []
        failures = 0
        for code, name, _is_st in universe:
            try:
                data = self._rows(
                    lambda c=code: self.bs.query_history_k_data_plus(
                        _bs_code(c), _DAILY_FIELDS,
                        start_date=d, end_date=d, frequency="d", adjustflag="2",
                    ),
                    label=f"daily:{code}",
                )
            except CollectorError as exc:
                failures += 1
                log.warning("baostock 日线跳过 %s: %s", code, exc)
                continue
            for r in data:
                if not r or len(r) < 12:
                    continue
                if r[11] != "1":  # tradestatus=0 停牌，不参与当日统计
                    continue
                close = _f(r[5])
                pre = _f(r[6])
                # isST 来自日线响应（r[12]），比股票名判断可靠：外部注入股票池时没有 name
                is_st = len(r) > 12 and r[12] == "1"
                ratio = schema.limit_ratio(code, "ST" if is_st else None, trade_date=d)
                rows.append({
                    "code": code,
                    "open": _f(r[2]), "high": _f(r[3]), "low": _f(r[4]), "close": close,
                    "pre_close": pre,
                    "volume": _f(r[7]), "amount": _f(r[8]),
                    "turnover": _f(r[9]), "pct_chg": _f(r[10]),
                    "adj_factor": None,
                    "is_limit_up": (
                        int(schema.is_at_limit(close, pre, ratio, up=True))
                        if close and pre else None
                    ),
                    "is_limit_down": (
                        int(schema.is_at_limit(close, pre, ratio, up=False))
                        if close and pre else None
                    ),
                    "is_st": int(is_st),
                })
        if failures and not rows:
            raise SourceUnavailable(f"baostock 日线全部失败（{failures} 只）")
        if failures:
            log.warning("baostock 日线部分失败 %d 只，已跳过", failures)
        return pd.DataFrame(rows)

def _bs_code(code: str) -> str:
    """600000.SH -> sh.600000"""
    digits, suffix = code.split(".")
    return f"{suffix.lower()}.{digits}"


def _f(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(out) else out
