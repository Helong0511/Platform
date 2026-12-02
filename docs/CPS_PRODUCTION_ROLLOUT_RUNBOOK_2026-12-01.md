# CPS 中转功能生产迁移与发布手册（2026-12-01）

> **状态：待生产预检；尚未执行生产迁移或真实下游回调。**
>
> 本手册只规定上线步骤。CI 通过不等于生产 DDL 风险已验证，也不代表可以跳过备份、凭据轮换或发布审批。

## 1. 变更范围

本次新增：

- \`cps_binding_configs\`：Advertiser 与 Publisher 的多对多绑定及独立扣量配置。
- \`cps_forward_decisions\`：每个上游事件、每个下游 Publisher 的冻结决策与金额快照。
- \`postback_forward_queue.cps_decision_id\`：将决策身份贯穿自动重试和人工补发。
- 管理端 CPS 绑定、统计、决策明细和转发记录页面/API。

迁移文件：

\`sql/migrations/20261201_cps_many_to_many_bindings.sql\`

迁移 revision：

\`20261201_cps_many_to_many_bindings\`

此迁移只新增 CPS 表及转发队列关联列/索引，不回写既有转化、CPL 扣减记录或上游原始金额。

## 2. 生产执行前的硬性门槛

以下任一项未完成，不得执行迁移：

- [ ] 已确认生产 MySQL 版本至少为 8.0.16，且目标库使用 InnoDB、utf8mb4。
- [ ] 已在与生产 MySQL 小版本、表结构、行数和索引规模相同的隔离副本上演练完整迁移。
- [ ] 已评估 \`postback_forward_queue\` 的行数、表大小、索引、磁盘空间、metadata lock 等待、复制延迟及业务写入影响。
- [ ] 已完成数据库全量备份，并在隔离环境验证恢复成功。
- [ ] 已核对目标代码 SHA 与 main 的发布提交一致。
- [ ] 已完成仓库既有 JWT、TLS、GAM 凭据轮换和 Git 历史敏感文件清理；不得把本次 CPS 合并视为这些事项已完成。
- [ ] 已确认 API/Scheduler 使用的 systemd migration gate 已安装并生效。
- [ ] 已确定维护窗口、回滚负责人、告警接收人和下游测试端点。

### 2.1 为什么必须先做等价副本演练

迁移包含：

- 两张新表及其唯一约束、外键、CHECK 约束和索引。
- 对既有 \`postback_forward_queue\` 执行 \`ALTER TABLE ADD COLUMN\` 和新增二级索引。

MySQL DDL 可能隐式提交，不能假设整个 migration 可事务回滚。添加列和索引的实际算法、锁行为及耗时受 MySQL 小版本、表结构、表大小和现有索引影响。不得仅凭“新增可空列”推断为无锁瞬时操作。

若等价副本演练显示 DDL 会长时间阻塞队列读写、需要 COPY 重建或造成不可接受的复制延迟，应暂停发布，重新设计在线变更步骤；不得在生产上试跑。

## 3. 发布前只读预检

先进入生产服务器，切换到应用目录：

\`\`\`bash
cd /data/Platform
\`\`\`

使用已批准的 MySQL 客户端凭据方式连接目标数据库。**不要把数据库密码直接写进命令行、shell 历史、日志或文档。**

在 MySQL 会话中执行只读检查：

\`\`\`sql
SELECT VERSION();

SELECT TABLE_NAME, ENGINE, TABLE_COLLATION
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN (
    'advertisers',
    'publishers',
    'postback_forward_queue'
  );

SELECT TABLE_ROWS AS estimated_forward_queue_rows, DATA_LENGTH, INDEX_LENGTH
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME = 'postback_forward_queue';

SELECT revision, status
FROM platform_schema_migrations
ORDER BY revision;
\`\`\`

预期：

- MySQL 版本不低于 8.0.16。
- 三张前置表均存在且 ENGINE 为 InnoDB。
- migration ledger 中不存在未调查的 \`running\` 或 \`failed\` revision。
- 记录 \`postback_forward_queue\` 行数、数据大小、索引大小，和隔离副本的演练规模对比。

如果 \`platform_schema_migrations\` 尚不存在，说明目标库初始化状态不符合当前发布假设；停止操作，先按独立的数据库初始化/升级方案处理，不要在此处直接导入 \`sql/platform.sql\`。

## 4. 备份要求

在任何 DDL 之前：

1. 完成 MySQL 全量备份。
2. 记录备份文件校验值、时间、数据库名、MySQL 版本和备份工具版本。
3. 将备份恢复到隔离数据库。
4. 核对核心表行数、关键索引、字符集和业务抽样。
5. 只有恢复验证通过，才可进入迁移窗口。

不得用仅有文件、但未验证可恢复的备份作为上线依据。

## 5. 执行 migration runner

仓库当前 systemd migration oneshot 为：

\`systemd/Platform-migrate.service\`

它使用 systemd \`LoadCredential\` 读取：

- \`/etc/platform/application-database-url\`
- \`/etc/platform/migration-database-url\`

不需要也不允许把真实 DSN 或密码放到命令行。服务依次执行：

1. \`python -m app.db.migrations validate\`
2. \`python -m app.db.migrations apply\`
3. \`python -m app.db.migrations status\`

维护窗口中先停止 API 与 Scheduler，避免业务流量在迁移期间进入：

\`\`\`bash
sudo systemctl stop Platform-backend.service Platform-scheduler.service
\`\`\`

重新执行 one-shot migration service：

\`\`\`bash
sudo systemctl restart Platform-migrate.service
sudo systemctl status Platform-migrate.service --no-pager
sudo journalctl -u Platform-migrate.service -n 200 --no-pager
\`\`\`

注意：

- 该服务会应用 manifest 中所有尚未应用的 migration，不仅是 CPS revision。执行前必须先确认所有 pending revision 都属于本次批准的发布范围。
- \`Platform-migrate.service\` 使用 \`RemainAfterExit=yes\`；如果此前已经成功退出，单纯 \`systemctl start\` 可能不会重新执行。部署新代码后使用 \`restart\` 触发新一轮 validate/apply/status。
- 若服务失败、超时或 ledger 出现 \`running\` / \`failed\`，立即停止后续启动步骤。DDL 可能已经部分完成，禁止盲目重跑、手工改 ledger 状态或直接删除表/列。
- 先检查数据库实际结构和已执行 DDL 边界，再制定经过审核的 forward-fix。

## 6. 迁移后只读核验

在 MySQL 会话中执行：

\`\`\`sql
SELECT revision, status
FROM platform_schema_migrations
WHERE revision = '20261201_cps_many_to_many_bindings';

SELECT TABLE_NAME, ENGINE
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('cps_binding_configs', 'cps_forward_decisions');

SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME = 'postback_forward_queue'
  AND COLUMN_NAME = 'cps_decision_id';

SELECT INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN (
    'cps_binding_configs',
    'cps_forward_decisions',
    'postback_forward_queue'
  )
ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX;
\`\`\`

必须确认：

- revision \`20261201_cps_many_to_many_bindings\` 状态为 \`applied\`。
- 两张 CPS 表存在且为 InnoDB。
- \`postback_forward_queue.cps_decision_id\` 为可空 BIGINT。
- \`cps_binding_configs\` 的唯一键是 \`(advertiser_id, publisher_id)\`，不得对单独 advertiser_id 或 publisher_id 建唯一约束。
- CPS 决策唯一键包含 platform、conversion_id、event_name、advertiser_id、publisher_id。
- 转发队列新增索引存在。
- 历史转化表和 CPL 相关列未被本迁移改写。

## 7. 启动服务与功能验收

迁移及只读核验全部成功后：

\`\`\`bash
sudo systemctl start Platform-backend.service Platform-scheduler.service
sudo systemctl status Platform-backend.service Platform-scheduler.service --no-pager
\`\`\`

API 与 Scheduler 的 systemd unit 应依赖 migration oneshot；如果依赖关系未生效，停止发布并先修复 systemd 配置。

使用专用测试 Advertiser 和测试 Publisher 验收，不要直接对真实财务流量做破坏性测试：

1. 一个 Advertiser 绑定两个 Publisher，分别设置不同扣量/扣金额比例。
2. 发送一个测试 conversion，确认生成两条不同 Publisher 的 CPS 决策和独立队列。
3. 将其中一个 Publisher 的扣量比例设为 100%，确认该目标不发送，另一个目标仍正常发送。
4. 将另一个 Publisher 的扣金额比例设为 100%，确认下游收到明确的 payout=0，而上游原始接收金额不变。
5. 用两个 Advertiser 发送相同 conversion_id 到同一个 Publisher，确认决策不串单。
6. 模拟一个 Publisher 超时/失败，确认另一个 Publisher 的队列仍独立完成。
7. 修改配置后重试旧事件，确认仍复用原决策快照，不重新抽样或重算金额。
8. 检查统计按币种分组，不能跨币种合计。

只读核验决策与队列：

\`\`\`sql
SELECT advertiser_id, publisher_id, decision, forward_status,
       original_amount, deducted_amount, final_amount, currency,
       created_at
FROM cps_forward_decisions
ORDER BY id DESC
LIMIT 100;

SELECT id, conversion_id, publisher_id, cps_decision_id,
       retry_count, next_retry_time
FROM postback_forward_queue
WHERE cps_decision_id IS NOT NULL
ORDER BY id DESC
LIMIT 100;
\`\`\`

验收结束后，清理测试绑定和测试事件前，先保留必要审计证据；不要删除正式 CPS 决策记录来“清理测试结果”。

## 8. 回滚原则

默认回滚方式是回滚应用代码，不自动回滚数据库 DDL。

- 新增 CPS 表、队列列和索引可以保留；旧代码忽略新增可空列。
- 若应用出现问题，先暂停 CPS 绑定或恢复旧应用行为；不要直接 DROP 表或删除决策记录。
- 如果迁移 ledger 显示 \`running\` 或 \`failed\`，必须先核对 DDL 实际状态，不能直接重跑。
- 删除 CPS 配置不会删除历史决策；历史决策快照是审计证据。
- 不得通过修改 \`postback_conversions.payout\`、\`original_payout\` 或 CPL 扣减记录来回滚 CPS。
- 任何结构性回退都必须在恢复验证过的数据库副本上先演练，并经数据库负责人批准。

## 9. 当前生产阻断项

本功能已经合并到 \`main\`，但**尚未部署生产**。生产执行前仍须完成：

- 仓库现存 JWT/TLS/GAM 凭据轮换及 Git 历史敏感文件清理。
- 仓库分支保护/必需检查等管理员级控制补齐。
- 目标生产 MySQL 等价副本 DDL 演练、备份恢复验证。
- 专用测试 Advertiser/Publisher 的真实下游回调验收。

在上述阻断项解除前，不得将“代码已合并”表述为“已上线”。


## 2026-12-02 CPS 双人审批补发 Worker / fencing 新增发布门槛

本次已合并到 main 的 CPS 受控补发相关变更包括：
- 20261202_cps_zzzz_controlled_retry_approval_outbox：双人审批 attempt/outbox；
- 20261202_cps_zzzzz_retry_dispatch_audit_actor：系统 Worker 结果追加式审计；
- 20261202_cps_zzzzz_retry_outbox_fencing：lease_owner、fencing_epoch、heartbeat_at、dispatch_deadline_at 和租约完整性 CHECK。

### 生产迁移前必须执行

1. 保持 CPS_CONTROLLED_RETRY_WORKER_ENABLED 未设置或明确为 false；CPS_CONTROLLED_RETRY_OUTBOX_RECOVERY_ONLY 也保持关闭。
2. 备份数据库并验证恢复到隔离实例成功。
3. 只读检查 cps_forward_retry_outbox 是否存在 status='processing'。若存在旧版租约记录，先停止所有相关 Worker，并逐笔核对是否可能已发送；不得直接清空或重新置为 pending。
4. 执行前两项 CPS retry migration 后再执行 fencing migration；fencing CHECK 会拒绝缺少 owner/epoch/heartbeat/deadline 的旧 processing 行并中止迁移。
5. 验证 manifest checksum、字段类型、CHECK 实际 enforced 状态及 pending/processing/terminal 状态转换。
6. 预生产环境先用隔离下游验证申请、双人审批、发送前校验、成功/失败/unknown、过期租约停车及系统审计；不得使用真实财务事件做破坏性测试。
7. 只有在 conversion/click attribution HMAC 字段覆盖审计、SECRET_KEY 轮换兼容策略、真实下游幂等/对账、密钥文件和备份恢复验收完成后，才可由财务与运维负责人共同批准小流量开启。

### 当前明确不具备生产放量条件的事项

- conversion/click 来源目前通过 HMAC 指纹绑定、金额/币种由决策快照绑定；上线前仍需逐字段验证 URL 占位符、GET/POST 参数覆盖完整，并制定 SECRET_KEY 轮换兼容策略。
- 真实 MySQL 多 Worker 并发、崩溃、超时、响应成功但 DB commit 失败的故障注入仍需完成。
- 尚未完成生产密钥/认证凭据配置、真实下游逐笔对账和生产迁移演练。

Worker 生产开关保持关闭；本手册更新不代表生产迁移或上线已执行。
