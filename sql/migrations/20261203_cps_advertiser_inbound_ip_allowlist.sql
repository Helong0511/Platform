-- CPS 上下游多对多绑定与逐下游决策表。
-- 独立于 CPL 扣减；不修改 postback_conversions 的 payout/original_payout。
-- 迁移前备份数据库并确认 advertisers、publishers 均为 InnoDB。

CREATE TABLE cps_binding_configs (
    id INT NOT NULL AUTO_INCREMENT,
    advertiser_id INT NOT NULL,
    publisher_id INT NOT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    enable_volume_deduction TINYINT(1) NOT NULL DEFAULT 0,
    volume_deduction_ratio DECIMAL(7,6) NOT NULL DEFAULT 0,
    volume_deduction_strategy VARCHAR(32) NOT NULL DEFAULT 'deterministic_hash',
    enable_amount_deduction TINYINT(1) NOT NULL DEFAULT 0,
    amount_deduction_ratio DECIMAL(7,6) NOT NULL DEFAULT 0,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT uq_cps_binding_advertiser_publisher UNIQUE (advertiser_id, publisher_id),
    CONSTRAINT fk_cps_binding_advertiser FOREIGN KEY (advertiser_id) REFERENCES advertisers(id) ON DELETE RESTRICT,
    CONSTRAINT fk_cps_binding_publisher FOREIGN KEY (publisher_id) REFERENCES publishers(id) ON DELETE RESTRICT,
    CONSTRAINT chk_cps_volume_ratio CHECK (volume_deduction_ratio >= 0 AND volume_deduction_ratio <= 1),
    CONSTRAINT chk_cps_amount_ratio CHECK (amount_deduction_ratio >= 0 AND amount_deduction_ratio <= 1),
    CONSTRAINT chk_cps_volume_strategy CHECK (volume_deduction_strategy = 'deterministic_hash'),
    KEY idx_cps_binding_advertiser_active (advertiser_id, is_active),
    KEY idx_cps_binding_publisher_active (publisher_id, is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE cps_forward_decisions (
    id BIGINT NOT NULL AUTO_INCREMENT,
    platform VARCHAR(50) NOT NULL,
    conversion_id VARCHAR(255) NOT NULL,
    event_name VARCHAR(100) NOT NULL DEFAULT '',
    advertiser_id INT NOT NULL,
    publisher_id INT NOT NULL,
    binding_config_id INT NULL,
    idempotency_key CHAR(64) NOT NULL,
    decision VARCHAR(24) NOT NULL,
    forward_status VARCHAR(24) NOT NULL DEFAULT 'pending',
    original_amount DECIMAL(24,6) NOT NULL,
    deducted_amount DECIMAL(24,6) NOT NULL DEFAULT 0,
    final_amount DECIMAL(24,6) NOT NULL,
    currency VARCHAR(10) NOT NULL,
    volume_deduction_ratio DECIMAL(7,6) NOT NULL DEFAULT 0,
    amount_deduction_ratio DECIMAL(7,6) NOT NULL DEFAULT 0,
    rule_snapshot TEXT NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    CONSTRAINT uq_cps_forward_decision_idempotency UNIQUE (idempotency_key),
    CONSTRAINT uq_cps_event_advertiser_publisher UNIQUE (platform, conversion_id, event_name, advertiser_id, publisher_id),
    CONSTRAINT fk_cps_decision_binding FOREIGN KEY (binding_config_id) REFERENCES cps_binding_configs(id) ON DELETE SET NULL,
    CONSTRAINT chk_cps_decision CHECK (decision IN ('forward', 'volume_deducted')),
    CONSTRAINT chk_cps_forward_status CHECK (forward_status IN ('pending', 'sent', 'failed', 'unknown', 'skipped')),
    KEY idx_cps_decision_advertiser_created (advertiser_id, created_at),
    KEY idx_cps_decision_publisher_created (publisher_id, created_at),
    KEY idx_cps_decision_status_created (forward_status, created_at),
    KEY idx_cps_decision_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- CPS 决策身份贯穿首次队列与失败重试；历史队列保持 NULL，继续旧转发行为。
ALTER TABLE postback_forward_queue
    ADD COLUMN cps_decision_id BIGINT NULL COMMENT 'CPS 下游决策 ID',
    ADD KEY idx_forward_queue_cps_decision (cps_decision_id);


-- CPS 上游入站来源 IP 白名单与拒绝审计（MySQL/InnoDB）。
ALTER TABLE advertisers
    ADD COLUMN cps_inbound_ip_whitelist TEXT NULL COMMENT 'CPS 入站 IP/CIDR 白名单，英文逗号分隔；空值拒绝';

CREATE TABLE cps_inbound_ip_denied_logs (
    id BIGINT NOT NULL AUTO_INCREMENT,
    advertiser_id INT NULL,
    platform VARCHAR(50) NOT NULL,
    source_ip VARCHAR(64) NOT NULL,
    deny_reason VARCHAR(100) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    KEY idx_cps_ip_denied_advertiser_created (advertiser_id, created_at),
    KEY idx_cps_ip_denied_ip_created (source_ip, created_at),
    CONSTRAINT fk_cps_ip_denied_advertiser FOREIGN KEY (advertiser_id)
        REFERENCES advertisers(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
