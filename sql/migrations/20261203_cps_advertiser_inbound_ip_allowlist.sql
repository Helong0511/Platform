-- CPS 上游入站来源 IP 白名单与拒绝审计（MySQL/InnoDB）。
-- 空白名单按 fail-closed 处理；每个广告主独立配置。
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
