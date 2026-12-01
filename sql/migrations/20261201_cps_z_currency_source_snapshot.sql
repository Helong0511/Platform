-- 为每条 CPS 决策保留币种来源快照，避免配置/历史数据变化后无法审计金额币种归因。
-- 旧记录使用 legacy_unknown；新决策从 PostbackConversion.currency_source 复制来源。
ALTER TABLE cps_forward_decisions
    ADD COLUMN currency_source VARCHAR(100) NOT NULL DEFAULT 'legacy_unknown'
    COMMENT '币种来源快照' AFTER currency;
