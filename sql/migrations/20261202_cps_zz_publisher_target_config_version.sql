-- 版本化冻结 Publisher 的 CPS 下游投递目标配置。
ALTER TABLE publishers
    ADD COLUMN cps_target_config_version BIGINT NOT NULL DEFAULT 1 COMMENT 'CPS 下游目标配置版本';
