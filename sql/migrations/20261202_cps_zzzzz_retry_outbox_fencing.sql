-- CPS 补发 Outbox 的 fencing 租约基础结构。
-- 此迁移只增加并校验租约元数据，不启动 Worker，也不会发送任何下游请求。
-- 旧记录均为 pending/未领取状态，新增字段使用 NULL/0 安全默认值。

SET @has_owner = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'cps_forward_retry_outbox'
      AND COLUMN_NAME = 'lease_owner'
      AND COLUMN_TYPE = 'varchar(128)'
      AND IS_NULLABLE = 'YES'
      AND CHARACTER_SET_NAME = 'ascii'
      AND COLLATION_NAME = 'ascii_bin'
);
SET @ddl = IF(
    @has_owner = 0,
    'ALTER TABLE cps_forward_retry_outbox ADD COLUMN lease_owner VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT ''领取任务的 Worker 实例标识'' AFTER lease_token',
    'SELECT 1'
);
PREPARE cps_retry_stmt FROM @ddl;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;

SET @has_epoch = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'cps_forward_retry_outbox'
      AND COLUMN_NAME = 'fencing_epoch'
      AND COLUMN_TYPE = 'bigint unsigned'
      AND IS_NULLABLE = 'NO'
      AND COLUMN_DEFAULT = '0'
);
SET @ddl = IF(
    @has_epoch = 0,
    'ALTER TABLE cps_forward_retry_outbox ADD COLUMN fencing_epoch BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT ''每次成功领取递增的 fencing 代数'' AFTER lease_owner',
    'SELECT 1'
);
PREPARE cps_retry_stmt FROM @ddl;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;

SET @has_heartbeat = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'cps_forward_retry_outbox'
      AND COLUMN_NAME = 'heartbeat_at'
      AND COLUMN_TYPE = 'datetime(6)'
      AND IS_NULLABLE = 'YES'
);
SET @ddl = IF(
    @has_heartbeat = 0,
    'ALTER TABLE cps_forward_retry_outbox ADD COLUMN heartbeat_at DATETIME(6) NULL COMMENT ''Worker 最近一次成功续租时间（数据库时钟）'' AFTER lease_expires_at',
    'SELECT 1'
);
PREPARE cps_retry_stmt FROM @ddl;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;

SET @has_deadline = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'cps_forward_retry_outbox'
      AND COLUMN_NAME = 'dispatch_deadline_at'
      AND COLUMN_TYPE = 'datetime(6)'
      AND IS_NULLABLE = 'YES'
);
SET @ddl = IF(
    @has_deadline = 0,
    'ALTER TABLE cps_forward_retry_outbox ADD COLUMN dispatch_deadline_at DATETIME(6) NULL COMMENT ''本次发送允许的最晚结束时间（数据库时钟）'' AFTER heartbeat_at',
    'SELECT 1'
);
PREPARE cps_retry_stmt FROM @ddl;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;

-- 旧版 Worker 若仍有 processing 租约，新增必填 fencing 字段前必须先停车核对。
-- 迁移不擅自把旧 processing 记录改回 pending，也不猜测其 HTTP 是否已送达。
SET @legacy_processing_count = (
    SELECT COUNT(*) FROM cps_forward_retry_outbox WHERE status = 'processing' AND (lease_owner IS NULL OR fencing_epoch <= 0 OR heartbeat_at IS NULL OR dispatch_deadline_at IS NULL)
);
SET @legacy_guard_sql = IF(
    @legacy_processing_count = 0,
    'SELECT 1',
    'SELECT * FROM __cps_retry_outbox_legacy_processing_requires_manual_reconciliation__'
);
PREPARE cps_retry_stmt FROM @legacy_guard_sql;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;

-- 若同名 CHECK 已存在但表达式不同，则验证失败，绝不把错误约束视为迁移成功。
SET @has_check = (
    SELECT COUNT(*)
    FROM information_schema.TABLE_CONSTRAINTS
    WHERE CONSTRAINT_SCHEMA = DATABASE()
      AND TABLE_NAME = 'cps_forward_retry_outbox'
      AND CONSTRAINT_NAME = 'chk_cps_retry_outbox_fencing_lease_v1'
      AND CONSTRAINT_TYPE = 'CHECK'
);
SET @ddl = IF(
    @has_check = 0,
    'ALTER TABLE cps_forward_retry_outbox ADD CONSTRAINT chk_cps_retry_outbox_fencing_lease_v1 CHECK ((status = ''processing'' AND lease_token IS NOT NULL AND CHAR_LENGTH(lease_token) = 32 AND lease_owner IS NOT NULL AND CHAR_LENGTH(lease_owner) BETWEEN 1 AND 128 AND fencing_epoch > 0 AND lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL AND dispatch_deadline_at IS NOT NULL AND lease_expires_at <= dispatch_deadline_at) OR (status <> ''processing'' AND lease_token IS NULL AND lease_owner IS NULL AND lease_expires_at IS NULL AND heartbeat_at IS NULL AND dispatch_deadline_at IS NULL))',
    'SELECT 1'
);
PREPARE cps_retry_stmt FROM @ddl;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;

SET @check_valid = (
    SELECT COUNT(*)
    FROM information_schema.TABLE_CONSTRAINTS tc
    JOIN information_schema.CHECK_CONSTRAINTS cc
      ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
     AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
    WHERE tc.CONSTRAINT_SCHEMA = DATABASE()
      AND tc.TABLE_NAME = 'cps_forward_retry_outbox'
      AND tc.CONSTRAINT_NAME = 'chk_cps_retry_outbox_fencing_lease_v1'
      AND tc.CONSTRAINT_TYPE = 'CHECK'
      AND tc.ENFORCED = 'YES'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%fencing_epoch%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%dispatch_deadline_at%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%lease_owner%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%heartbeat_at%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%status = ''processing''%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%status <> ''processing''%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%char_length(lease_token) = 32%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%char_length(lease_owner) between 1 and 128%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%lease_expires_at <= dispatch_deadline_at%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%lease_token is null%'
      AND LOWER(cc.CHECK_CLAUSE) LIKE '%lease_owner is null%'
);
SET @column_count = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'cps_forward_retry_outbox'
      AND COLUMN_NAME IN ('lease_owner', 'fencing_epoch', 'heartbeat_at', 'dispatch_deadline_at')
);
SET @verify_sql = IF(@column_count = 4 AND @check_valid = 1, 'SELECT 1', 'SELECT * FROM __cps_retry_outbox_fencing_validation_failed__');
PREPARE cps_retry_stmt FROM @verify_sql;
EXECUTE cps_retry_stmt;
DEALLOCATE PREPARE cps_retry_stmt;
