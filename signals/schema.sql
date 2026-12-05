-- 信号结果表（signals 包自维护，不属于 contracts/，不改 contracts）。
-- 与 contracts/db-schema.sql 的 signal_def 配套：signal_def 存声明，signal_result 存命中。
-- 所有行必须带 disclaimer 与 status，未回测信号不得展示为可执行。

CREATE TABLE IF NOT EXISTS signal_result (
  signal_id     TEXT    NOT NULL,
  signal_version TEXT   NOT NULL,
  trade_date    DATE    NOT NULL,          -- 运行截止交易日（as_of）
  code          TEXT    NOT NULL,
  hit_date      DATE    NOT NULL,          -- 命中日（首阴日 / 信号当日）
  direction     INTEGER NOT NULL,          -- -1 / 0 / 1
  score         REAL,                      -- 0..1
  reason        TEXT    NOT NULL,
  status        TEXT    NOT NULL DEFAULT 'draft',
  disclaimer    TEXT    NOT NULL DEFAULT '研究参考 · 不可执行 · 未回测',
  params_json   TEXT    NOT NULL,
  created_at    TIMESTAMP NOT NULL,
  PRIMARY KEY (signal_id, signal_version, trade_date, code)
);
CREATE INDEX IF NOT EXISTS idx_signal_result_date ON signal_result(trade_date);
CREATE INDEX IF NOT EXISTS idx_signal_result_code ON signal_result(code, hit_date);
