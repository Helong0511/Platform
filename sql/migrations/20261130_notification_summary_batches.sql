-- 持久化 hourly/daily 汇总通知批次与 Telegram 外部发送不确定状态。
-- 状态进入 sending 后若进程崩溃，不自动重发；后续 reconciler 必须转 unknown 等待人工核实。
CREATE TABLE IF NOT EXISTS notification_summary_batches (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    batch_key CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    queue_key VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    frequency VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    client_id INT NULL,
    product_id INT NULL,
    telegram_chat_id VARCHAR(100) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    payload_json MEDIUMTEXT NOT NULL,
    message_text TEXT NULL,
    status VARCHAR(20) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'pending',
    attempt_count INT UNSIGNED NOT NULL DEFAULT 0,
    lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    lease_expires_at DATETIME(6) NULL,
    telegram_message_id BIGINT NULL,
    last_error_type VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    sent_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_notification_summary_batch_key (batch_key),
    KEY idx_notification_summary_status_lease (status, lease_expires_at, id),
    KEY idx_notification_summary_client_created (client_id, created_at, id),
    KEY idx_notification_summary_product_created (product_id, created_at, id),
    CONSTRAINT fk_notification_summary_client
        FOREIGN KEY (client_id) REFERENCES clients(id) ON DELETE SET NULL,
    CONSTRAINT fk_notification_summary_product
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL,
    CONSTRAINT chk_notification_summary_frequency
        CHECK (frequency IN ('hourly', 'daily')),
    CONSTRAINT chk_notification_summary_status
        CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'unknown', 'dead_letter')),
    CONSTRAINT chk_notification_summary_lease_pair
        CHECK (
            (lease_token IS NULL AND lease_expires_at IS NULL)
            OR (lease_token IS NOT NULL AND CHAR_LENGTH(lease_token) = 32 AND lease_expires_at IS NOT NULL)
        ),
    CONSTRAINT chk_notification_summary_sent_at
        CHECK ((status = 'sent' AND sent_at IS NOT NULL) OR (status <> 'sent' AND sent_at IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
COMMENT='Postback hourly/daily 汇总通知持久化批次与发送状态';
