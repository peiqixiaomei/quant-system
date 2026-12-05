-- DB schema v0.4（B5/B1 共同维护；行情库 DuckDB/SQLite，业务库 SQLite）
-- 约定：所有时间用 DATE/TIMESTAMP；as_of 用于防未来函数。
--
-- v0.4 变更（仅注释与文档，无 DDL 改动，向后兼容）：
--   * paper_order 明确「一列两义」：pending 时 price=委托价 / trade_date=委托日；
--     filled 后同一行被改写为 price=成交价 / trade_date=成交日 / qty=实际成交量。
--     费用不落库，由 engine.matcher.FeeModel 从成交额确定性重算。
--     若要保留委托价与成交价并存，需新增 fill_price / fill_qty / fill_date / fee 列，
--     属 DDL 变更，留待 owner 决定（见 contracts/data-dictionary.md G13）。
--   * 预警表（alert_rule / alert）由 alerts 包自维护，见 alerts/schema.sql，
--     本文件不重复声明，避免两处 DDL 漂移。

-- ===== 行情库 market =====
CREATE TABLE IF NOT EXISTS stock_daily (
  code          TEXT    NOT NULL,
  trade_date    DATE    NOT NULL,
  open          REAL, high REAL, low REAL, close REAL,
  pre_close     REAL,
  volume        BIGINT,
  amount        REAL,
  pct_chg       REAL,
  turnover      REAL,
  adj_factor    REAL,
  is_limit_up   BOOLEAN,
  is_limit_down BOOLEAN,
  is_st         BOOLEAN,
  as_of         TIMESTAMP NOT NULL,
  PRIMARY KEY (code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_stock_daily_date ON stock_daily(trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_daily_code_date ON stock_daily(code, trade_date);

CREATE TABLE IF NOT EXISTS sector_daily (
  sector_code TEXT NOT NULL, sector_name TEXT,
  trade_date  DATE NOT NULL,
  pct_chg REAL, amount REAL, rank INTEGER, up_count INTEGER, down_count INTEGER,
  as_of TIMESTAMP NOT NULL,
  PRIMARY KEY (sector_code, trade_date)
);

CREATE TABLE IF NOT EXISTS fund_flow (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  main_net_inflow REAL, super_large REAL, large REAL, medium REAL, small REAL,
  as_of TIMESTAMP NOT NULL,
  PRIMARY KEY (code, trade_date)
);

CREATE TABLE IF NOT EXISTS lhb_seat (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  seat_name TEXT, side TEXT, buy_amount REAL, sell_amount REAL,
  as_of TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS limit_up_pool (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  limit_type TEXT, board_count INTEGER, first_time TEXT, last_time TEXT,
  as_of TIMESTAMP NOT NULL,
  PRIMARY KEY (code, trade_date)
);

-- ===== 主数据（v0.2 新增）=====
CREATE TABLE IF NOT EXISTS stock_meta (
  code     TEXT PRIMARY KEY,
  name     TEXT,
  is_st    BOOLEAN,
  board    TEXT,
  as_of    TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_industry (
  code        TEXT PRIMARY KEY,
  sector_code TEXT NOT NULL,
  sector_name TEXT,
  as_of       TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stock_industry_sector ON stock_industry(sector_code);

-- ===== 业务库 business =====
CREATE TABLE IF NOT EXISTS signal_def (
  id TEXT PRIMARY KEY, name TEXT, version TEXT, params_json TEXT,
  status TEXT DEFAULT 'draft', disclaimer TEXT DEFAULT '研究参考 · 不可执行 · 未回测'
);

CREATE TABLE IF NOT EXISTS backtest_run (
  run_id TEXT PRIMARY KEY, signal_id TEXT, params_json TEXT,
  data_version TEXT, metrics_json TEXT, created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS paper_account (
  account_id TEXT PRIMARY KEY, name TEXT, cash REAL, created_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS paper_order (
  order_id TEXT PRIMARY KEY, account_id TEXT, code TEXT, side TEXT,
  qty INTEGER, price REAL, status TEXT, trade_date DATE, created_at TIMESTAMP
);
-- 见文件头 v0.4 说明：qty/price/trade_date 在 filled 后被改写为成交值，
-- 原始委托价与委托日不单独保留。费用不落库，按 FeeModel 重算。
CREATE TABLE IF NOT EXISTS paper_position (
  account_id TEXT, code TEXT, qty INTEGER, avg_cost REAL,
  PRIMARY KEY (account_id, code)
);
