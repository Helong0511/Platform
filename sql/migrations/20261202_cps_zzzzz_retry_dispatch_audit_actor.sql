-- CPS 补发审计支持系统 Worker 结果，区分用户与系统动作。
ALTER TABLE cps_forward_retry_audits
    MODIFY COLUMN actor_user_id INT NULL,
    ADD COLUMN actor_type VARCHAR(16) NOT NULL DEFAULT 'user' AFTER actor_user_id;

ALTER TABLE cps_forward_retry_audits
    DROP CHECK chk_cps_retry_audit_action,
    ADD CONSTRAINT chk_cps_retry_audit_action CHECK (
        action IN ('requested', 'approved', 'rejected', 'sent', 'failed', 'unknown', 'lease_expired')
    ),
    ADD CONSTRAINT chk_cps_retry_audit_actor_type CHECK (
        actor_type IN ('user', 'system')
    );
