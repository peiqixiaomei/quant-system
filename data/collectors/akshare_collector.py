"""AkShare 适配层。

数据集覆盖（本网络实测可用性见 data/README.md）：

| dataset          | AkShare 接口                                   | 备注 |
| ---------------- | ---------------------------------------------- | ---- |
| stock_daily      | stock_zh_a_spot（新浪快照）                     | 单日全市场，未复权 |
|                  |                                                | turnover 缺失留 NULL |
| limit_up_pool    | stock_zt_pool_em / _zbgc_em / _dtgc_em          | zt/zb/dt 三类合并 |
| lhb_seat         | stock_lhb_detail_em + stock_lhb_stock_detail_em | 逐股取营业部明细 |
| fund_flow        | stock_fund_flow_individual（同花顺）            | 仅总净额 |
|                  |                                                | 四档明细缺失留 NULL |
| sector_daily     | stock_board_industry_summary_ths + name_ths     | 行业板块 |
| stock_fina       | stock_yjbb_em                                   | 契约缺表，落地会报错 |

东财 push2/push2his 在本环境被网络层拒绝（RemoteDisconnected），因此
stock_zh_a_hist / stock_zh_a_spot_em / stock_individual_fund_flow_rank 不可用。
"""
from __future__ import annotations

import logging

import pandas as pd

from . import schema
from .base import (
    BaseCollector,
    CollectorConfig,
    CollectorError,
    DataContractError,
    DatasetUnsupported,
    SourceUnavailable,
    compact,
    with_retry,
)

log = logging.getLogger("data.collectors.akshare")


def _import_ak():
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise SourceUnavailable("未安装 akshare，请 pip install akshare") from exc
    return ak


class AkShareCollector(BaseCollector):
    name = "akshare"
    supported = frozenset({
        "stock_daily", "limit_up_pool", "lhb_seat", "fund_flow",
        "sector_daily", "stock_fina",
    })

    def __init__(self, config: CollectorConfig | None = None):
        super().__init__(config or CollectorConfig(retries=3, min_interval=0.2, jitter=0.3))
        self._ak = None

    @property
    def ak(self):
        if self._ak is None:
            self._ak = _import_ak()
        return self._ak

    # ------------------------------------------------------------------ 分发
    def _fetch(self, dataset: str, date: str) -> pd.DataFrame:
        handler = {
            "stock_daily": self._stock_daily,
            "limit_up_pool": self._limit_up_pool,
            "lhb_seat": self._lhb_seat,
            "fund_flow": self._fund_flow,
            "sector_daily": self._sector_daily,
            "stock_fina": self._stock_fina,
        }.get(dataset)
        if handler is None:
            raise DatasetUnsupported(f"akshare 不支持 {dataset}")
        return handler(date)

    # ------------------------------------------------------------- 日线快照
    def _stock_daily(self, date: str) -> pd.DataFrame:
        """新浪全市场快照（单日）。只保留该交易日收盘后的数据。"""
        raw = self._call(self.ak.stock_zh_a_spot, label="stock_zh_a_spot")
        if raw is None or raw.empty:
            return schema.empty("stock_daily")
        cols = list(raw.columns)
        if len(cols) < 13:
            raise DataContractError(f"stock_zh_a_spot 列数异常: {cols}")
        df = pd.DataFrame({
            "code": raw[cols[0]].map(schema.normalize_code),
            "name": raw[cols[1]],
            "close": pd.to_numeric(raw[cols[2]], errors="coerce"),
            "pre_close": pd.to_numeric(raw[cols[7]], errors="coerce"),
            "open": pd.to_numeric(raw[cols[8]], errors="coerce"),
            "high": pd.to_numeric(raw[cols[9]], errors="coerce"),
            "low": pd.to_numeric(raw[cols[10]], errors="coerce"),
            "volume": pd.to_numeric(raw[cols[11]], errors="coerce"),
            "amount": pd.to_numeric(raw[cols[12]], errors="coerce"),
            "pct_chg": pd.to_numeric(raw[cols[4]], errors="coerce"),
        })
        df = df[df["code"].notna()].copy()
        if df.empty:
            return schema.empty("stock_daily")
        # 快照的 pct_chg 由昨收推算，缺失时补算（非补 0，是定义式）
        need = df["pct_chg"].isna() & df["pre_close"].gt(0)
        df.loc[need, "pct_chg"] = (df.loc[need, "close"] / df.loc[need, "pre_close"] - 1) * 100
        # 停牌/无成交：成交量 0 视为无效样本，剔除（契约：停牌日不参与涨跌幅统计）
        df = df[df["volume"].fillna(0) > 0].copy()
        # 涨停/跌停按板别阈值 + ST 标记判定
        limits = [
            self._limit_flags(code, name, close, pre, date)
            for code, name, close, pre in zip(df["code"], df["name"], df["close"], df["pre_close"])
        ]
        df["is_limit_up"] = [x[0] for x in limits]
        df["is_limit_down"] = [x[1] for x in limits]
        # 逐日 ST（v0.3）：快照源只有名称，按名称判 ST；缺失不写 1
        df["is_st"] = [int("ST" in str(n).upper()) for n in df["name"]]
        # 新浪快照未复权、无换手率/复权因子：留 NULL，不补 0
        df["turnover"] = None
        df["adj_factor"] = None
        return df

    @staticmethod
    def _limit_flags(code: str, name, close, pre_close,
                     trade_date: str | None = None) -> tuple[int | None, int | None]:
        if (
            close is None or pre_close is None
            or pd.isna(close) or pd.isna(pre_close) or pre_close <= 0
        ):
            return None, None
        ratio = schema.limit_ratio(code, name, trade_date=trade_date)
        up = schema.is_at_limit(float(close), float(pre_close), ratio, up=True)
        down = schema.is_at_limit(float(close), float(pre_close), ratio, up=False)
        return int(up), int(down)

    # ------------------------------------------------------------- 涨停/炸板/跌停
    def _limit_up_pool(self, date: str) -> pd.DataFrame:
        d = compact(date)
        frames: list[pd.DataFrame] = []
        calls = {
            "zt": (self.ak.stock_zt_pool_em, {"date": d}),
            "zb": (self.ak.stock_zt_pool_zbgc_em, {"date": d}),
            "dt": (self.ak.stock_zt_pool_dtgc_em, {"date": d}),
        }
        errors = []
        for kind, (fn, kwargs) in calls.items():
            try:
                raw = self._call(fn, label=f"stock_zt_pool_{kind}", **kwargs)
            except CollectorError as exc:
                errors.append(f"{kind}: {exc}")
                continue
            if raw is None or raw.empty:
                continue
            frames.append(self._map_limit_pool(raw, kind))
        if not frames:
            if errors and len(errors) == len(calls):
                raise SourceUnavailable("涨停池三类接口全部失败: " + "; ".join(errors))
            return schema.empty("limit_up_pool")
        return pd.concat(frames, ignore_index=True)

    def _map_limit_pool(self, raw: pd.DataFrame, kind: str) -> pd.DataFrame:
        col = {c: c for c in raw.columns}

        def pick(*names):
            for n in names:
                if n in col:
                    return raw[n]
            return pd.Series([None] * len(raw), index=raw.index)

        if kind == "zt":
            board = pd.to_numeric(pick("连板数"), errors="coerce")
            first, last = pick("首次封板时间"), pick("最后封板时间")
        elif kind == "zb":
            # 炸板池无连板数；涨停统计形如 "6/3"（近 6 日 3 板）
            stat = pick("涨停统计").astype(str)
            board = stat.str.split("/").str[-1].replace({"": None, "nan": None})
            board = pd.to_numeric(board, errors="coerce")
            first, last = pick("首次封板时间"), pd.Series([None] * len(raw))
        else:  # dt
            board = pd.to_numeric(pick("连续跌停"), errors="coerce")
            first, last = pd.Series([None] * len(raw)), pick("最后封板时间")

        return pd.DataFrame({
            "code": pick("代码").map(schema.normalize_code),
            "limit_type": kind,
            "board_count": board,
            "first_time": _fmt_time(first),
            "last_time": _fmt_time(last),
        }).dropna(subset=["code"])

    # ------------------------------------------------------------- 龙虎榜席位
    def _lhb_seat(self, date: str) -> pd.DataFrame:
        d = compact(date)
        summary = self._call(
            self.ak.stock_lhb_detail_em, label="stock_lhb_detail_em",
            start_date=d, end_date=d,
        )
        if summary is None or summary.empty:
            return schema.empty("lhb_seat")
        codes = sorted({str(c).zfill(6) for c in summary.get("代码", [])})
        rows: list[dict] = []
        failures: list[str] = []
        for code in codes:
            for side, flag in (("buy", "买入"), ("sell", "卖出")):
                try:
                    detail = self._call(
                        self.ak.stock_lhb_stock_detail_em,
                        label=f"lhb_detail:{code}:{side}",
                        symbol=code, date=d, flag=flag,
                    )
                except CollectorError as exc:
                    failures.append(f"{code}/{side}: {exc}")
                    continue
                if detail is None or detail.empty:
                    continue
                for _, r in detail.iterrows():
                    rows.append({
                        "code": schema.normalize_code(code),
                        "seat_name": r.get("交易营业部名称"),
                        "buy_amount": _num(r.get("买入金额")),
                        "sell_amount": _num(r.get("卖出金额")),
                        "side": side,
                    })
        if not rows:
            if failures:
                raise SourceUnavailable(f"龙虎榜席位全部失败（{len(failures)} 例）: {failures[0]}")
            return schema.empty("lhb_seat")
        if failures:
            log.warning("龙虎榜席位部分失败 %d 例，已跳过: %s", len(failures), failures[0])
        out = pd.DataFrame(rows)
        # 同一席位可能因多个「上榜原因」重复出现；契约无 reason 列，按业务键合并金额
        out = (
            out.groupby(["code", "seat_name", "side"], as_index=False, dropna=False)
            # min_count=1：全为空时保持 NULL，不补 0
            .agg(
                buy_amount=("buy_amount", lambda s: s.sum(min_count=1)),
                sell_amount=("sell_amount", lambda s: s.sum(min_count=1)),
            )
        )
        return out

    # ------------------------------------------------------------- 资金流
    def _fund_flow(self, date: str) -> pd.DataFrame:
        raw = self._call(
            self.ak.stock_fund_flow_individual, label="stock_fund_flow_individual",
            symbol="即时",
        )
        if raw is None or raw.empty:
            return schema.empty("fund_flow")
        # 同花顺只给「净额」，四档（超大/大/中/小）无源 -> NULL
        # 注意：股票代码是 int64，000001 会变成 1，必须先补足 6 位再归一化
        return pd.DataFrame({
            "code": raw["股票代码"].map(lambda v: schema.normalize_code(str(v).zfill(6))),
            "main_net_inflow": raw["净额"].map(schema.parse_amount_cn),
            "super_large": None,
            "large": None,
            "medium": None,
            "small": None,
        }).dropna(subset=["code"])

    # ------------------------------------------------------------- 板块日线
    def _sector_daily(self, date: str) -> pd.DataFrame:
        summary = self._call(
            self.ak.stock_board_industry_summary_ths, label="stock_board_industry_summary_ths",
        )
        if summary is None or summary.empty:
            return schema.empty("sector_daily")
        try:
            names = self._call(
                self.ak.stock_board_industry_name_ths, label="stock_board_industry_name_ths"
            )
        except CollectorError:
            names = None
        code_map: dict[str, str] = {}
        if names is not None and not names.empty:
            code_map = {str(n): str(c) for n, c in zip(names["name"], names["code"])}
        pct = pd.to_numeric(summary["涨跌幅"], errors="coerce")
        df = pd.DataFrame({
            "sector_code": summary["板块"].map(lambda n: code_map.get(str(n), f"ths-{n}")),
            "sector_name": summary["板块"],
            "pct_chg": pct,
            "amount": pd.to_numeric(summary["总成交额"], errors="coerce") * 1e8,  # 亿元 -> 元
            "rank": pct.rank(ascending=False, method="min").astype("Int64"),
            "up_count": pd.to_numeric(summary["上涨家数"], errors="coerce"),
            "down_count": pd.to_numeric(summary["下跌家数"], errors="coerce"),
        })
        return df.dropna(subset=["sector_code"])

    # ------------------------------------------------------------- 财务
    def _stock_fina(self, date: str) -> pd.DataFrame:
        """取 date 所在季度末的业绩报表（report_date=季度末，announce_date=公告日）。

        契约（data-dictionary）定义了 stock_fina，但 db-schema.sql 无该表；
        落地器会明确报错，需走契约决策门补表。
        """
        ts = pd.Timestamp(date)
        # 只取「已结束」的季度：若算出的季度末晚于请求日，回退一个季度，避免未来数据
        quarter_end = (ts + pd.offsets.QuarterEnd(startingMonth=12)).normalize()
        if quarter_end > ts:
            quarter_end = (quarter_end - pd.offsets.QuarterEnd()).normalize()
        d = quarter_end.strftime("%Y%m%d")
        raw = self._call(self.ak.stock_yjbb_em, label="stock_yjbb_em", date=d)
        if raw is None or raw.empty:
            return schema.empty("stock_fina")
        return pd.DataFrame({
            "code": raw["股票代码"].map(schema.normalize_code),
            "report_date": quarter_end.strftime("%Y-%m-%d"),
            "announce_date": (
                pd.to_datetime(raw["最新公告日期"], errors="coerce").dt.strftime("%Y-%m-%d")
            ),
            "roe": pd.to_numeric(raw["净资产收益率"], errors="coerce"),
            "revenue_yoy": pd.to_numeric(raw["营业总收入-同比增长"], errors="coerce"),
            "profit_yoy": pd.to_numeric(raw["净利润-同比增长"], errors="coerce"),
        }).dropna(subset=["code"])

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def _call(fn, *, label: str, **kwargs):
        try:
            return with_retry(
                lambda: fn(**kwargs),
                attempts=2,
                base_delay=1.0,
                retry_on=(ConnectionError, TimeoutError, OSError),
                label=label,
            )
        except (ConnectionError, TimeoutError, OSError) as exc:
            raise SourceUnavailable(f"{label} 网络不可达: {exc}") from exc
        except CollectorError:
            raise
        except Exception as exc:  # akshare 内部各种异常
            msg = str(exc)
            if any(
                k in msg
                for k in ("ProxyError", "Max retries", "RemoteDisconnected", "Connection aborted")
            ):
                raise SourceUnavailable(f"{label} 网络不可达: {msg[:160]}") from exc
            raise DataContractError(f"{label} 失败: {msg[:160]}") from exc


def _num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(out) else out


def _fmt_time(series: pd.Series) -> pd.Series:
    """'092500' -> '09:25:00'；其他原样返回（None 保持 None）。"""
    def one(v):
        s = str(v).strip() if v is not None and not (isinstance(v, float) and pd.isna(v)) else ""
        if len(s) == 6 and s.isdigit():
            return f"{s[:2]}:{s[2:4]}:{s[4:]}"
        return s or None
    return series.map(one)
