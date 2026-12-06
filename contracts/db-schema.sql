-- DB schema v0.9（B5/B1 共同维护；行情库 DuckDB/SQLite，业务库 SQLite）
-- 约定：所有时间用 DATE/TIMESTAMP；as_of 用于防未来函数。
--
-- v0.8 并入 v0.5 草稿（paper_order 日期拆分）：
--   * paper_order 用 order_date 保存决策日、fill_date 保存成交日，不再用
--     trade_date 一列两义。price/qty 仍按 pending=委托值、filled=成交值使用。
--   * 旧库由 paper.migrations.migrate_order_dates 迁移：filled 行 fill_date=原
--     trade_date，order_date 取 created_at 的日期且不得晚于 fill_date，否则 NULL；
--     pending/rejected 行 order_date=原 trade_date，fill_date=NULL。
--   * 费用不落库，由 engine.matcher.FeeModel 从成交额确定性重算。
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
  qty INTEGER, price REAL, status TEXT, order_date DATE, fill_date DATE,
  created_at TIMESTAMP
);
-- 见文件头 v0.8 说明：order_date 是决策日，fill_date 是成交日；pending 时
-- fill_date 为 NULL，filled 后 qty/price 改写为实际成交值。
CREATE TABLE IF NOT EXISTS paper_position (
  account_id TEXT, code TEXT, qty INTEGER, avg_cost REAL,
  PRIMARY KEY (account_id, code)
);

-- ===== 收盘后批量调度（v0.9 新增）=====
-- 一步一行：同一 (trade_date, kind) 只有一条当前状态记录；重试原地递增 attempt，
-- 已成功再跑（--force）留 forced=true，安全跳过只累加 skip_count。
-- kind: signal | alert | report；status: running | success | failed | skipped。
CREATE TABLE IF NOT EXISTS batch_run (
  run_id      TEXT    PRIMARY KEY,
  kind        TEXT    NOT NULL,
  trade_date  DATE    NOT NULL,
  status      TEXT    NOT NULL,
  started_at  TIMESTAMP NOT NULL,
  finished_at TIMESTAMP,
  error       TEXT,
  attempt     INTEGER NOT NULL DEFAULT 1,
  forced      BOOLEAN NOT NULL DEFAULT FALSE,
  skip_count  INTEGER NOT NULL DEFAULT 0,
  detail_json TEXT,
  updated_at  TIMESTAMP NOT NULL,
  UNIQUE (trade_date, kind)
);
CREATE INDEX IF NOT EXISTS idx_batch_run_date ON batch_run(trade_date);
CREATE INDEX IF NOT EXISTS idx_batch_run_status ON batch_run(status);
