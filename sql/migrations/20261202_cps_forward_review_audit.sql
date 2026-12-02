-- CPS unknown 投递结果人工核对审计；仅追加记录，不自动触发重发。
CREATE TABLE cps_forward_review_audits (
    id INT NOT NULL AUTO_INCREMENT,
    decision_id BIGINT NOT NULL,
    actor_user_id INT NOT NULL,
    outcome VARCHAR(32) NOT NULL,
    reason VARCHAR(1000) NOT NULL,
    evidence_reference VARCHAR(500) NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT fk_cps_review_decision FOREIGN KEY (decision_id)
        REFERENCES cps_forward_decisions(id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_review_actor FOREIGN KEY (actor_user_id)
        REFERENCES users(id) ON DELETE RESTRICT,
    CONSTRAINT chk_cps_review_outcome CHECK (
        outcome IN ('confirmed_delivered', 'confirmed_not_delivered', 'inconclusive')
    ),
    KEY idx_cps_review_decision_created (decision_id, created_at),
    KEY idx_cps_review_actor_created (actor_user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
