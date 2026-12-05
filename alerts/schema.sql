-- 预警结果表（alerts 包自维护，不属于 contracts/，不改 contracts）。
-- 契约 contracts/openapi.yaml v0.3 只有 `GET /alerts` 的占位定义，响应 schema 待升契约，
-- 见 alerts/README.md「待升契约」。

-- 规则声明快照：便于审计「某天的预警是哪版规则、用什么参数算出来的」。
CREATE TABLE IF NOT EXISTS alert_rule (
  rule_id        TEXT    NOT NULL,
  rule_version   TEXT    NOT NULL,
  name           TEXT    NOT NULL,
  severity       TEXT    NOT NULL,       -- info | low | medium | high
  scope          TEXT    NOT NULL,       -- symbol | market
  status         TEXT    NOT NULL,       -- active | watch | retired
  params_json    TEXT    NOT NULL,
  condition      TEXT    NOT NULL,
  as_of_rule     TEXT    NOT NULL,
  created_at     TIMESTAMP NOT NULL,
  PRIMARY KEY (rule_id, rule_version)
);

-- 预警实例：同一 (rule_id, trade_date, symbol, evidence_key) 唯一，重跑 upsert。
CREATE TABLE IF NOT EXISTS alert (
  alert_id       TEXT    NOT NULL,
  rule_id        TEXT    NOT NULL,
  rule_version   TEXT    NOT NULL,
  trade_date     DATE    NOT NULL,       -- 收盘后评估的 as-of 交易日
  symbol         TEXT    NOT NULL,       -- 个股代码；市场级规则为 MARKET
  severity       TEXT    NOT NULL,
  evidence_key   TEXT    NOT NULL,       -- 同一规则同一天同股的证据键（去重维度）
  reason         TEXT    NOT NULL,
  evidence_json  TEXT    NOT NULL,
  params_json    TEXT    NOT NULL,
  disclaimer     TEXT    NOT NULL DEFAULT '研究参考 · 不可执行 · 未回测',
  created_at     TIMESTAMP NOT NULL,
  updated_at     TIMESTAMP NOT NULL,
  PRIMARY KEY (rule_id, trade_date, symbol, evidence_key)
);
CREATE INDEX IF NOT EXISTS idx_alert_date ON alert(trade_date);
CREATE INDEX IF NOT EXISTS idx_alert_rule_date ON alert(rule_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_alert_symbol_date ON alert(symbol, trade_date);
