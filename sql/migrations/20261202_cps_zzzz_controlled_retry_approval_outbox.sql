-- CPS unknown 经双人审批的独立补发 attempt/outbox；此迁移不启用任何发送 Worker。
CREATE TABLE cps_forward_retry_attempts (
    id BIGINT NOT NULL AUTO_INCREMENT,
    decision_id BIGINT NOT NULL,
    attempt_number INT NOT NULL,
    request_key CHAR(64) NOT NULL,
    requested_by_user_id INT NOT NULL,
    approved_by_user_id INT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'awaiting_approval',
    reason VARCHAR(1000) NOT NULL,
    evidence_reference VARCHAR(500) NOT NULL,
    approval_reason VARCHAR(1000) NULL,
    target_snapshot_ciphertext LONGTEXT NOT NULL,
    target_snapshot_key_version VARCHAR(32) NOT NULL,
    target_fingerprint CHAR(64) NOT NULL,
    publisher_config_version BIGINT NOT NULL,
    final_amount DECIMAL(24,6) NOT NULL,
    currency VARCHAR(10) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    approved_at DATETIME(6) NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT fk_cps_retry_attempt_decision FOREIGN KEY (decision_id)
        REFERENCES cps_forward_decisions(id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_retry_attempt_requester FOREIGN KEY (requested_by_user_id)
        REFERENCES users(id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_retry_attempt_approver FOREIGN KEY (approved_by_user_id)
        REFERENCES users(id) ON DELETE RESTRICT,
    CONSTRAINT uq_cps_retry_attempt_number UNIQUE (decision_id, attempt_number),
    CONSTRAINT uq_cps_retry_attempt_request_key UNIQUE (decision_id, request_key),
    CONSTRAINT chk_cps_retry_attempt_status CHECK (
        status IN ('awaiting_approval', 'approved', 'rejected', 'sent', 'failed', 'unknown')
    ),
    KEY idx_cps_retry_attempt_status_created (status, created_at),
    KEY idx_cps_retry_attempt_requester_created (requested_by_user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE cps_forward_retry_outbox (
    id BIGINT NOT NULL AUTO_INCREMENT,
    attempt_id BIGINT NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'pending',
    available_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    lease_token CHAR(32) NULL,
    lease_expires_at DATETIME(6) NULL,
    dispatch_count INT NOT NULL DEFAULT 0,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT fk_cps_retry_outbox_attempt FOREIGN KEY (attempt_id)
        REFERENCES cps_forward_retry_attempts(id) ON DELETE RESTRICT,
    CONSTRAINT uq_cps_retry_outbox_attempt UNIQUE (attempt_id),
    CONSTRAINT chk_cps_retry_outbox_status CHECK (
        status IN ('pending', 'processing', 'sent', 'failed', 'unknown')
    ),
    KEY idx_cps_retry_outbox_claim (status, available_at, id),
    KEY idx_cps_retry_outbox_lease (status, lease_expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE cps_forward_retry_audits (
    id BIGINT NOT NULL AUTO_INCREMENT,
    attempt_id BIGINT NOT NULL,
    actor_user_id INT NOT NULL,
    action VARCHAR(24) NOT NULL,
    reason VARCHAR(1000) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT fk_cps_retry_audit_attempt FOREIGN KEY (attempt_id)
        REFERENCES cps_forward_retry_attempts(id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_retry_audit_actor FOREIGN KEY (actor_user_id)
        REFERENCES users(id) ON DELETE RESTRICT,
    CONSTRAINT chk_cps_retry_audit_action CHECK (
        action IN ('requested', 'approved', 'rejected')
    ),
    KEY idx_cps_retry_audit_attempt_created (attempt_id, created_at),
    KEY idx_cps_retry_audit_actor_created (actor_user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
