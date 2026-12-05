-- 报告表（alerts 包自维护，落在独立的 reports SQLite 库，不属于 contracts/）。
-- 契约见 contracts/openapi.yaml v0.6 的 Report / ReportList。
--
-- 幂等：主键 (trade_date, report_type)，同日重跑 upsert 覆盖同一条记录。
-- 可复现：content_json 是确定性内容（稳定排序、无时间戳），generated_at 独立成列，
-- 只记录生成时刻，不进入 content，不影响同输入对比。

CREATE TABLE IF NOT EXISTS report (
  trade_date     DATE    NOT NULL,
  report_type    TEXT    NOT NULL,       -- daily_review | research
  schema_version TEXT    NOT NULL,
  data_as_of     DATE    NOT NULL,       -- 报告数据截至日，恒等于 trade_date
  has_data       INTEGER NOT NULL,       -- 1/0：当日 canonical 是否有行情数据
  disclaimer     TEXT    NOT NULL DEFAULT '研究参考 · 不可执行 · 未回测',
  content_json   TEXT    NOT NULL,       -- 确定性 JSON（键排序、无时间戳）
  markdown       TEXT    NOT NULL,       -- 同内容渲染的 markdown（无时间戳）
  generated_at   TIMESTAMP NOT NULL,     -- 仅记录生成时刻，不参与内容对比
  PRIMARY KEY (trade_date, report_type)
);
CREATE INDEX IF NOT EXISTS idx_report_date ON report(trade_date);
CREATE INDEX IF NOT EXISTS idx_report_type ON report(report_type);
