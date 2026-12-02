-- CPS 首次决策绑定的加密下游目标快照；历史记录保持 NULL 并继续 fail-closed 校验。
ALTER TABLE cps_forward_decisions
    ADD COLUMN target_snapshot_ciphertext LONGTEXT NULL,
    ADD COLUMN target_snapshot_key_version VARCHAR(32) NULL;
