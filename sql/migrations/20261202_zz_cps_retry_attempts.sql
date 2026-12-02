-- CPS unknown 决策的双人审批补发尝试与追加式审计；不会将原决策重置为 pending。
CREATE TABLE cps_forward_retry_attempts (
    id BIGINT NOT NULL AUTO_INCREMENT,
    decision_id BIGINT NOT NULL,
    attempt_no INT NOT NULL,
    request_key VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    requested_by_user_id INT NOT NULL,
    approved_by_user_id INT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'awaiting_approval',
    reason VARCHAR(1000) NOT NULL,
    evidence_reference VARCHAR(500) NOT NULL,
    approval_reason VARCHAR(1000) NULL,
    approval_evidence_reference VARCHAR(500) NULL,
    target_snapshot_digest VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    final_amount DECIMAL(24,6) NOT NULL,
    currency VARCHAR(10) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    approved_at DATETIME(6) NULL,
    started_at DATETIME(6) NULL,
    completed_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_cps_retry_request_key (request_key),
    UNIQUE KEY uq_cps_retry_decision_attempt (decision_id, attempt_no),
    KEY idx_cps_retry_decision_created (decision_id, created_at),
    KEY idx_cps_retry_status_created (status, created_at),
    CONSTRAINT fk_cps_retry_decision FOREIGN KEY (decision_id)
        REFERENCES cps_forward_decisions (id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_retry_requested_by FOREIGN KEY (requested_by_user_id)
        REFERENCES users (id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_retry_approved_by FOREIGN KEY (approved_by_user_id)
        REFERENCES users (id) ON DELETE RESTRICT,
    CONSTRAINT chk_cps_retry_attempt_status CHECK (
        status IN ('awaiting_approval', 'queued', 'sending', 'sent', 'unknown', 'rejected')
    ),
    CONSTRAINT chk_cps_retry_separation_of_duties CHECK (
        approved_by_user_id IS NULL OR approved_by_user_id <> requested_by_user_id
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE cps_forward_retry_audits (
    id BIGINT NOT NULL AUTO_INCREMENT,
    attempt_id BIGINT NOT NULL,
    actor_user_id INT NOT NULL,
    action VARCHAR(24) NOT NULL,
    reason VARCHAR(1000) NOT NULL,
    evidence_reference VARCHAR(500) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_cps_retry_audit_attempt_created (attempt_id, created_at),
    KEY idx_cps_retry_audit_actor_created (actor_user_id, created_at),
    CONSTRAINT fk_cps_retry_audit_attempt FOREIGN KEY (attempt_id)
        REFERENCES cps_forward_retry_attempts (id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_retry_audit_actor FOREIGN KEY (actor_user_id)
        REFERENCES users (id) ON DELETE RESTRICT,
    CONSTRAINT chk_cps_retry_audit_action CHECK (
        action IN ('requested', 'approved', 'rejected', 'started', 'sent', 'unknown')
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE postback_forward_queue
    ADD COLUMN retry_attempt_id BIGINT NULL,
    ADD CONSTRAINT fk_forward_queue_cps_retry_attempt FOREIGN KEY (retry_attempt_id)
        REFERENCES cps_forward_retry_attempts (id) ON DELETE RESTRICT,
    ADD UNIQUE KEY uq_forward_queue_retry_attempt (retry_attempt_id);
