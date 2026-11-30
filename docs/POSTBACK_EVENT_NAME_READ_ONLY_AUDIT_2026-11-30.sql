-- Postback event_name 历史数据只读审计（MySQL 8）
-- 目的：为 Issue #146 提供 NULL/空白、规范化重复组、待审批与正式表交叉重复的只读证据。
-- 安全：本文件只有 SELECT；不执行 UPDATE/DELETE/ALTER，不回填、不合并、不删除业务记录。
--
-- 建议：先在只读副本执行；若只能查询主库，安排低峰并先评估 EXPLAIN/表规模。
-- 全表 GROUP BY 可能消耗较多 I/O/临时表空间。不要在高峰期直接执行全量重复扫描。
-- 查询只输出 conversion_id 的 SHA-256，不输出原始 conversion_id、IP、raw_data 等敏感字段。
--
-- 规范化规则与 app/core/postback_event_name.py 一致：
-- NULL、空字符串、纯空白 -> 'default'；其他值使用 TRIM(event_name)。
-- MySQL 分组/比较遵循字段 collation，与当前索引的比较语义保持一致。
--
-- 每条 SELECT 可独立执行。需要一致快照时，在只读连接中按需执行：
-- SET TRANSACTION READ ONLY;
-- START TRANSACTION WITH CONSISTENT SNAPSHOT;
-- ...执行查询...
-- ROLLBACK;
-- 长时间一致性快照会延长 InnoDB undo 保留时间；大表审计建议在只读副本分批完成。

-- 1. 正式表与待审批表的 NULL/空白概况。
SELECT
    'postback_conversions' AS table_name,
    COUNT(*) AS total_rows,
    SUM(event_name IS NULL) AS null_event_name_rows,
    SUM(event_name IS NOT NULL AND TRIM(event_name) = '') AS blank_event_name_rows
FROM postback_conversions;

SELECT
    'pending_postback_conversions' AS table_name,
    COUNT(*) AS total_rows,
    SUM(event_name IS NULL) AS null_event_name_rows,
    SUM(event_name IS NOT NULL AND TRIM(event_name) = '') AS blank_event_name_rows
FROM pending_postback_conversions;

-- 2. 正式表按应用规范化规则聚合后的重复组。
-- 这些组在修复/加约束前必须逐组裁决；不能自动删除或合并财务转化。
SELECT
    platform,
    SHA2(conversion_id, 256) AS conversion_id_sha256,
    COALESCE(NULLIF(TRIM(event_name), ''), 'default') AS normalized_event_name,
    COUNT(*) AS row_count,
    GROUP_CONCAT(id ORDER BY id SEPARATOR ',') AS conversion_row_ids
FROM postback_conversions
GROUP BY
    platform,
    conversion_id,
    COALESCE(NULLIF(TRIM(event_name), ''), 'default')
HAVING COUNT(*) > 1
ORDER BY row_count DESC, platform
LIMIT 500;

-- 3. 仍处于 pending 状态的待审批表规范化重复组。
-- 已审批/已拒绝记录不纳入此项，避免将正常审批历史误报为当前待处理重复。
SELECT
    platform,
    SHA2(conversion_id, 256) AS conversion_id_sha256,
    COALESCE(NULLIF(TRIM(event_name), ''), 'default') AS normalized_event_name,
    COUNT(*) AS row_count,
    GROUP_CONCAT(id ORDER BY id SEPARATOR ',') AS pending_row_ids
FROM pending_postback_conversions
WHERE status = 'pending'
GROUP BY
    platform,
    conversion_id,
    COALESCE(NULLIF(TRIM(event_name), ''), 'default')
HAVING COUNT(*) > 1
ORDER BY row_count DESC, platform
LIMIT 500;

-- 4. 当前 pending 记录与正式转化表之间，按规范化幂等身份匹配的交叉重复。
-- 结果可能代表待审批队列遗留、并发审批边界或已存在正式转化；必须结合审批审计逐条判断。
-- 不会把 pending 记录状态改为 approved，也不会删除任何一侧记录。
SELECT
    p.id AS pending_row_id,
    c.id AS conversion_row_id,
    p.platform,
    SHA2(p.conversion_id, 256) AS conversion_id_sha256,
    COALESCE(NULLIF(TRIM(p.event_name), ''), 'default') AS normalized_event_name,
    p.created_at AS pending_created_at,
    c.created_at AS conversion_created_at
FROM pending_postback_conversions AS p
JOIN postback_conversions AS c
  ON c.platform = p.platform
 AND c.conversion_id = p.conversion_id
 AND COALESCE(NULLIF(TRIM(c.event_name), ''), 'default')
     = COALESCE(NULLIF(TRIM(p.event_name), ''), 'default')
WHERE p.status = 'pending'
ORDER BY p.created_at, p.id
LIMIT 500;

-- 5. 交叉重复总量（同一 pending 记录可能匹配多条正式记录，因此同时输出匹配行数和 pending ID 数）。
SELECT
    COUNT(*) AS matching_pair_count,
    COUNT(DISTINCT p.id) AS affected_pending_row_count,
    COUNT(DISTINCT c.id) AS affected_conversion_row_count
FROM pending_postback_conversions AS p
JOIN postback_conversions AS c
  ON c.platform = p.platform
 AND c.conversion_id = p.conversion_id
 AND COALESCE(NULLIF(TRIM(c.event_name), ''), 'default')
     = COALESCE(NULLIF(TRIM(p.event_name), ''), 'default')
WHERE p.status = 'pending';
