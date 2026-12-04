# Migration Runner 操作说明（2026-11-13）

> **文档状态说明（2026-11-20）**：本文按日期追加审计记录；第 7、8、14 节中的 PR、分支和 CI 状态是对应审计日期的历史快照，不应作为当前 GitHub 状态使用。PR #1 已于 2026-11-18 合并至 `main`（merge commit `ba972a3f9f6d79bf290b137d71bfb2cb5fd936eb`）。当前迁移执行门禁、部署限制和待办事项，以本文明确标注的持续有效要求及当前代码/CI 为准。

## 1. 当前功能

仓库提供以下命令：

```bash
python -m app.db.migrations validate
python -m app.db.migrations status
python -m app.db.migrations apply
```

- `validate`：离线校验 manifest、文件 SHA-256 和 SQL 分句，不连接数据库。
- `status`：只读查询 `platform_schema_migrations`，不创建表、不执行 DDL。
- `apply`：通过专用 MySQL 迁移账号执行待应用的增量 migration。

## 2. 运行前提

1. MySQL 版本至少 8.0.16。
2. 连接字符集为 utf8mb4。
3. `MIGRATION_DATABASE_URL` 必须显式设置为 `mysql+aiomysql` DSN；systemd 生产服务通过 `LoadCredential` 读取，不使用环境变量传递密码。
4. 应用数据库也必须为 MySQL，且与迁移 DSN 指向同一数据库名、同一服务器端点（TCP 主机/端口或 Unix Socket）；迁移账号用户名必须不同于应用运行账号。systemd 生产部署通过 `LoadCredential` 分别提供应用 DSN 与迁移 DSN；手工/CI 环境可通过 `DATABASE_URL` / `SQLALCHEMY_DATABASE_URI` 和 `MIGRATION_DATABASE_URL` 提供，任何不匹配均 fail closed。
5. 目标数据库必须由受控 provisioning 预先创建并选定。完整基线导入时使用 MySQL 客户端显式指定目标库，例如 `mysql --default-character-set=utf8mb4 --database=<目标库> < sql/platform.sql`；基线文件不再自行 CREATE DATABASE 或 USE。Runner 只执行 `app/db/migrations/manifest.py` 登记的增量 migration，不会导入 `sql/platform.sql`。

示例仅展示变量形式，不要把真实密码提交到仓库或写入命令历史：

```bash
export DATABASE_URL='mysql+aiomysql://<application_user>:<password>@<db-host>:3306/platform?charset=utf8mb4'
export MIGRATION_DATABASE_URL='mysql+aiomysql://<migration_user>:<password>@<db-host>:3306/platform?charset=utf8mb4'
python -m app.db.migrations validate
python -m app.db.migrations status
python -m app.db.migrations apply
```

## 3. 执行语义

- Runner 使用单个物理 MySQL connection，从 `GET_LOCK` 到 `RELEASE_LOCK` 不切换连接。
- 每个 revision 在执行 SQL 前先写入 `running`。
- 所有语句按顺序执行；每条语句结果集会被消费并关闭。
- 全部成功后写入 `applied`。
- 明确失败写入 `failed`；连接中断时可能保留 `running`。
- MySQL DDL 会隐式提交，不能假设整份 migration 可以事务回滚。
- 出现 `running` 或 `failed` 时，Runner 会停止，不会自动重跑；先检查 schema 实际状态、DDL 已完成边界和 checksum，再制定单独 forward-fix。
- `status` 返回非零阻断码时，不得忽略后启动部署。

## 4. 基线文件安全边界

`sql/platform.sql` 是完整 schema 快照，含 `DROP TABLE IF EXISTS` 和客户端 DELIMITER / routine 定义；当前快照不包含 `CREATE DATABASE` 或 `USE`，由 provisioning 预先创建目标库，并通过 MySQL 客户端 `--database=<目标库>` 显式选择。它不是增量 migration，也不是 Runner 的输入。

- 只允许在全新或可丢弃数据库上使用经过审核的初始化流程。
- 截至 2026-11-27，本分支 manifest 登记 39 条 revision；执行前必须以目标提交中的 `manifest.py` 和 SQL 文件集合为准，先运行 `validate`，再核对 `status` 与目标环境基线版本。该数量会随新增迁移变化，不应作为永久常量。
- 绝不能把它用于已有数据库升级。
- 不要把“ORM 表名覆盖测试通过”误认为所有列、索引、外键、CHECK 和字符集都已完成物理结构核验。

## 5. MySQL DDL 在线变更风险

当前 migration 中的部分 `ALTER TABLE ... ADD COLUMN ... AFTER ...` 未显式指定 `ALGORITHM`。MySQL 8.0 会优先使用受支持的 `INSTANT`，但当操作不满足 `INSTANT` 条件时，可能退回 `INPLACE` 或 `COPY`；后两者的表重建/并发访问特性不同。尤其当前 Runner 最低版本是 8.0.16，而 `INSTANT ADD COLUMN` 在 8.0.29 之前只允许追加到列尾，当前 migration 使用 `AFTER` 指定列位置，因此不能仅凭版本号推断会采用 INSTANT。

上线前必须在与目标环境相同的 MySQL 小版本、表结构、行数和索引规模的隔离副本上演练每条 DDL，记录实际算法、耗时、metadata lock 等待、复制延迟和写入影响。未完成演练前，不得在大表上直接执行这些 migration。后续应根据正式支持的 MySQL 最低版本，决定是否统一要求 `ALGORITHM=INSTANT`（不支持时立即失败）或采用受控在线变更工具；不得让 MySQL 静默退回高影响算法。

参考：
- MySQL 8.0 `ALTER TABLE` 算法说明：https://dev.mysql.com/doc/refman/8.0/en/alter-table.html
- MySQL 8.0 InnoDB Online DDL 限制：https://dev.mysql.com/doc/refman/8.0/en/innodb-online-ddl-operations.html

## 6. 当前尚未达到生产使用条件

- API/Scheduler lifespan 已移除 `create_database()` 与 `Base.metadata.create_all()`，启动时只读检查 migration revision 和 ORM 表/列是否存在。
- 旧的 `create_tables()` / `create_database()` 兼容入口目前均 fail-closed，不再执行 DDL；仍需全仓搜索并核验所有遗留调用点、脚本入口和间接调用。
- 本条记录 2026-11-21 PR #88 之前的 main 基线：当时 `Platform-backend.service` 与 `Platform-scheduler.service` 尚未依赖独立 migration oneshot。PR #88（本分支）补入 `Platform-migrate.service`、Backend/Scheduler 强依赖及 systemd LoadCredential；在 PR 合并、unit 安装并完成目标 Ubuntu 验收前，仍不得认为发布顺序门禁已在生产生效。
- 新库基线导入、旧库升级、备份恢复、worker pause/resume 和失败人工恢复演练仍未完成。

因此：当前命令和 CI 仅证明隔离测试环境中的 Runner 与只读启动 gate 行为；未完成真实新库/旧库部署演练前，不能在生产执行，也不能宣称上线就绪。


## 7. 当前隔离验收记录

- PR HEAD：`6394f63976a79ffdbfe414dc46060db4f7773b76`。
- GitHub Actions Run #43398657923：Backend 669 passed、1 skipped、1 warning；Frontend 依赖审计、Lint、Build、Playwright Mock API E2E 全部通过。
- 该结果只覆盖 GitHub Actions 临时 MySQL/Redis 与合成数据；不代表空库完整导入、旧库真实规模升级、备份恢复或生产 DDL 风险演练已经完成。
- **历史状态（2026-11-13）**：当时 PR #1 为 Open / Draft；该状态已于 2026-11-18 结束，PR #1 后续已合并。此条仅保留历史审计背景，不代表当前 PR 状态。


## 8. 第三方上报平台标识二进制排序规则迁移（2026-11-14）

新增 revision：`20261114_third_party_report_platform_binary_collation`。

- ORM 模型与基线 schema 将 `third_party_report_logs.platform` 明确设为 `utf8mb4_bin`，确保数据库平台标识比较与应用层精确字符串身份一致。
- 增量 SQL 将既有列调整为 `VARCHAR(100) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL DEFAULT NULL`；不重写历史 platform 值或 event_key。
- 迁移通过 `information_schema.COLUMNS` 判断目标结构，已符合时跳过 ALTER；执行后再次核验结构，核验失败必须让 migration 失败，不得写入 applied。
- 该 ALTER 可能重建关联索引。正式环境执行前，必须在同版本、同结构、相近数据量和索引规模的隔离副本测量 DDL 算法、耗时、metadata lock、复制延迟、磁盘峰值和业务写入影响；未演练前禁止直接生产执行。
- CI 新增真实 MySQL migration 测试：从旧 `utf8mb4_0900_ai_ci` 列升级，连续执行 migration 两次，并检查精确比较、历史值保留和索引保留。测试只覆盖 CI 临时 MySQL，不代表生产大表在线 DDL 演练或备份恢复已通过。
- **历史状态（2026-11-14）**：当时 CI 正在对该 migration 测试修正进行复验；该句仅记录当时的执行状态。当前验证结果应查询对应提交的 GitHub Actions，不得将此历史状态作为当前 CI 状态。
- **历史状态（2026-11-14）**：当时 PR #1 为 Open / Draft；该状态已于 2026-11-18 结束，PR #1 后续已合并。生产副本 DDL 演练要求仍然有效：未经目标环境等价副本演练，不得将该迁移部署到生产。

MySQL 官方参考：
- Collation 与大小写敏感比较：https://dev.mysql.com/doc/refman/8.0/en/case-sensitivity.html
- ALTER TABLE 行为与算法：https://dev.mysql.com/doc/refman/8.0/en/alter-table.html
- 字符串类型与字符集/排序规则：https://dev.mysql.com/doc/refman/8.0/en/string-type-syntax.html

## 9. 管理员 Outbox 重试与审计事务一致性（2026-11-14）

管理员手动重试不是直接发送 HTTP 请求，而是将失败 Outbox 事件重新置为待处理。该状态变更与“谁在何时触发了重试”的审计记录必须同生共死。

- API 现在把请求依赖注入的同一个数据库 session 传给 `retry_report_log`。
- 重试 SQL 更新不再在核心函数内提前独立 commit；随后写入的管理员操作审计日志由 API 的统一 commit 一起提交。
- 若审计写入或统一 commit 失败，重试状态变更不会单独落库，避免出现“事件已重新排队但审计日志缺失”。
- 独立调用 `retry_report_log(log_id)` 的兼容路径仍使用自己的 session 并提交；管理 API 必须传入共享 session。
- 新增单元测试验证传入共享 session 时核心函数不会自行 commit。
- 现在每条事件增加独立 `manual_retry_count`，历史记录迁移时默认为 0；管理员重新入队通过条件 UPDATE 原子递增，单条事件整个生命周期最多人工重新入队 3 次。自动 `attempt_count` 仍只表示当前自动重试周期，重置它不会重置人工累计次数。
- 达到 3 次后，API 不再允许人工重新入队；需要进一步处置时应走独立的事件纠错/补偿流程，不得直接改数据库计数或反复重置自动次数。当前上限是保守的代码策略，业务负责人仍需确认是否符合运营要求。
- 重试动作仍与管理员审计日志在同一事务提交；每次成功入队都会产生管理员操作审计记录。审计日志保留、查询/导出权限及不可篡改性仍需专项验收。

## 10. 审计日志防清空与留存边界（2026-11-14）

审计日志属于安全追踪证据，不应提供普通业务管理员可直接清空的入口。原管理端“清除全部日志”会对 user_audit_logs 执行 MySQL TRUNCATE 和 ALTER TABLE AUTO_INCREMENT = 1，具有不可恢复的数据破坏能力，并且 DDL 隐式提交，无法与“清空动作自身的审计记录”放入同一个普通事务。

本轮已移除该破坏性功能的完整调用链：

- 删除后端 DELETE /api/v1/audit-logs/clear-all 路由。
- 删除服务层执行 TRUNCATE / 重置自增 ID 的方法。
- 删除管理端“清除全部日志”按钮、二次确认处理和对应 composable 状态。
- 删除前端 API 客户端中的清空接口封装。
- 审计查询、详情和统计功能保留，不影响正常日志检索。

运营要求：

- 不允许通过管理端清空、重置或覆盖审计历史。
- 如因法规或隐私政策需要到期处置，应设计独立的、受控的保留期归档/脱敏/销毁流程；必须先归档、记录审批和执行证据，并保证操作记录写入独立的防篡改审计介质，不能复用普通管理员的清表功能。
- 审计日志的查询、导出权限与业务操作权限应分离；后续还需验证导出水印/访问审计、最小权限、留存期限、备份恢复及不可篡改存储。
- 当前移除的是在线清空入口，不代表已经完成法规留存策略或 WORM/外部不可变存储建设。


## 11. 前端错误上报的敏感信息边界（2026-11-14）

- 前端错误消息与堆栈通过 JSON 请求体提交，不再拼接到 URL 查询参数；服务端 Pydantic schema 对字段长度实施入口校验。
- 客户端错误日志写入前，仅保留发生页面的 path，不记录 URL host、query 或 fragment，避免 OAuth code、广告参数或临时凭据进入审计详情。
- 错误消息、堆栈和错误类型对常见 Bearer、token/password/secret/api-key 赋值及邮箱做脱敏；字段仍有长度上限。
- 错误上报失败日志只记录异常类型，不输出异常原文，防止数据库/网络异常把敏感值再次写入应用日志。
- 以上属于针对前端错误上报路径的定向脱敏，不等于所有通用审计写入调用的递归脱敏已经完成。`log_user_action` 的通用 `details`、`request_params` 仍需继续审计调用点与字段语义，不能仅依赖本节保证所有审计内容无敏感信息。
- 未认证错误上报端点仍需单独完成速率限制、体积限制、来源滥用防护与保留策略验收；不得因已加入 CSRF 说明就视为匿名端点具备完整滥用防护。


## 12. 通用审计写入的递归凭据脱敏（2026-11-14）

- `log_user_action` 是审计日志统一写入入口；现在 `request_params` 与 `details` 在 JSON 序列化前统一递归处理，不再只过滤顶层字段。
- 对常见凭据字段名进行大小写/分隔符归一化后匹配，包括 password/passwd、token/access_token/refresh_token、secret/client_secret、api_key、authorization、cookie/set-cookie、private_key、session_id、CSRF/XSRF 与通用 key；命中字段值替换为 `[REDACTED]`。
- 对普通字符串值中的 Bearer 凭据和常见 `token=...`、`password:...` 等赋值形式做二次过滤；`error_message` 同样经过此处理。
- 递归深度上限为 12，日期继续转为 ISO 字符串；列表/元组/集合统一序列化为数组。
- 该规则是常见凭据的防御性过滤，不是任意秘密识别器；业务调用方仍不得把完整请求体、原始凭据或不必要的个人信息传入审计接口。新凭据命名必须同步扩充规则与回归测试。
- 未登录 `/api/v1/audit-logs/client-error` 已在 `RateLimitMiddleware` 中单独使用 `client-error` bucket，生产/默认请求上限再收紧为最多 10 次/分钟（以客户端 IP 为计数维度）；Redis 不可用时回退进程内计数，跨 worker 一致性会下降，需监控 Redis 降级状态。
- 审计日志查看权限、外部不可变归档、数据库账号禁止 UPDATE/DELETE、保留期和备份恢复演练仍是独立待办；本次递归脱敏不代表这些控制已完成。
## 13. 历史审计详情读取时的二次脱敏（2026-11-14）

- 通用审计写入脱敏不能追溯清理上线前已经落库的记录；详情 API 必须在响应边界再次解析并脱敏 `request_params`、`details` 与 `error_message`。
- 详情响应 Schema 显式包含 `details`，由同一脱敏函数处理后再序列化，避免前端读取历史明文凭据。
- 敏感字段匹配保留 `accessToken`、`client-secret`、`api_key`、Authorization、Cookie 等明确凭据名称；不把通用业务字段 `key` 一概判为凭据，避免损坏关联键、业务标识。
- 未知对象不再展开 `__dict__`，避免对象内部属性被意外写入审计记录；不可序列化对象以类型标记替代。
- 该修复只覆盖审计详情 API 的历史记录读取路径；数据库中旧值仍然存在，不代表已完成静态数据清理。需要清理数据库时，应另行设计备份、审计与可回滚的数据迁移。
- 审计详情目前仍由 `require_admin` 角色保护；系统当前角色模型没有经过确认的细粒度审计查看权限。上线前仍需评估管理员是否应默认看到完整请求上下文，以及是否需要拆分基础详情与敏感字段授权。
- 匿名客户端错误上报虽有独立 10 次/分钟 IP 限流且继续要求 CSRF，但应用层尚未建立对 chunked/缺失 Content-Length 请求体的统一硬上限。生产反向代理也必须配置请求体大小限制；在代理配置和端到端验证完成前，不应把 Pydantic 字段长度约束视为完整的请求体 DoS 防护。


## 14. 全量 Migration DDL 风险盘点（2026-11-16）

本节是 2026-11-16 的历史静态盘点，依据当时分支 `fix/non-credential-hardening-2026-11` 的 `app/db/migrations/manifest.py` 和其中登记的 13 个 SQL 文件逐项检查。它是 DDL 风险分级，不代表已在目标 MySQL 版本、目标表规模或生产数据上执行；当前 migration 清单以 `main` 的 manifest 为准。

### 14.1 逐项盘点

| Revision | 主要结构变更 | 静态风险与上线前要求 |
|---|---|---|
| `20261110_short_link_click_sync_idempotency` | 新建同步批次表 | 新表创建；需验证目标库中同名表的完整列、索引、字符集与引擎，不能只依赖 `IF NOT EXISTS`。 |
| `20261110_third_party_report_event_idempotency` | 在既有上报日志表增加 event_key（指定 AFTER）、回填、改 NOT NULL、创建唯一索引、删除旧索引 | **高风险**：包含历史数据回填和多次 ALTER；唯一索引可能扫描/构建大表索引；回填可能产生大量 redo/undo 与复制流量；删旧索引前必须确认新唯一约束与旧查询路径。 |
| `20261111_cap_reservation_ledger` | 新建 CAP 预留账本表 | 新表创建；核验完整物理结构、唯一约束、索引和字符集。 |
| `20261111_third_party_report_outbox` | 在上报日志表连续增加多列（多处指定 AFTER）并增加 due 索引 | **高风险**：多个 ALTER 分开执行；MySQL 8.0.16 下指定列位置的 ADD COLUMN 不能假定 INSTANT；索引构建需要评估表扫描、I/O、复制延迟和 metadata lock。 |
| `20261112_third_party_report_pii_retention` | 在两张既有日志表增加清理时间列并增加索引 | **高风险**：两张日志表分别执行 ALTER/索引创建；必须分别测量，不能以一张表的演练结果代表另一张。 |
| `20261113_cap_reservation_key_hex` | 增加 CHECK 约束 | 需核验存量数据全部满足约束、目标 MySQL 版本对 CHECK 的执行语义，以及约束添加时的扫描/锁影响。 |
| `20261113_cap_reservation_schema_guard` | 结构核验/保护逻辑 | 主要是前置结构验证；需确认遇到不匹配结构时 fail closed，不能误把“表存在”视为 schema 正确。 |
| `20261113_third_party_report_identity_scope` | 增加 platform、identity_scope、destination_pixel_id 列并增加复合索引 | **高风险**：既有大表多列 ALTER 与复合索引构建；历史记录归属保持 unresolved 是正确的保守策略，但仍需评估默认值写入、行版本和索引构建开销。 |
| `20261113_third_party_report_identity_scope_constraints` | 增加 CHECK 约束 | 需在真实结构副本验证历史 NULL / legacy_unresolved 行与约束兼容，并检查约束确实被目标 MySQL 版本执行。 |
| `20261113_third_party_report_identity_scope_locks` | 新建身份锁表 | 新表创建；检查字符集/排序规则、主键、唯一键及表结构漂移保护。 |
| `20261114_third_party_report_manual_retry_budget` | 在上报日志表增加 manual_retry_count | **中高风险**：既有表 ADD COLUMN；必须明确算法和写入可用性要求，并验证旧记录默认值与 ORM 默认值一致。 |
| `20261114_third_party_report_platform_binary_collation` | 修改 platform 列字符集/排序规则 | **高风险**：既有列定义变更且可能影响关联索引；必须在同版本、相近数据量副本测量实际算法、索引重建、磁盘峰值、metadata lock 和复制延迟。 |

### 14.2 MySQL 算法不能靠“默认在线”推断

MySQL 官方手册明确说明：省略 `ALGORITHM` 时，服务器优先使用支持的 INSTANT，否则使用 INPLACE；若 INPLACE 不支持，还可能使用 COPY。COPY 会复制整表且不允许并发 DML。指定算法则要求服务器使用该算法，不支持时直接失败。见：

- ALTER TABLE 算法、COPY 行为和 LOCK 语义：https://dev.mysql.com/doc/refman/8.0/en/alter-table.html
- InnoDB Online DDL 支持矩阵：https://dev.mysql.com/doc/refman/8.0/en/innodb-online-ddl-operations.html
- Online DDL 性能与并发：https://dev.mysql.com/doc/refman/8.0/en/innodb-online-ddl-performance.html

MySQL 8.0.29 之前，INSTANT ADD COLUMN 只能追加到表尾；8.0.29 起才支持放在任意位置。因此本项目当前最低版本 8.0.16，不能将带 `AFTER` 的 ADD COLUMN 当作 INSTANT。官方说明：https://dev.mysql.com/doc/relnotes/mysql/8.0/en/news-8-0-29.html

### 14.3 执行门禁

在满足以下条件之前，不得把上述迁移标记为生产可执行：

1. 为每个 revision 记录目标 MySQL 精确小版本、存储引擎、表行数/数据量、索引规模、表空间类型和关键配置。
2. 在同版本、同结构、相近数据量的隔离副本逐条执行；记录实际算法（不得只记录 SQL 返回成功）、执行耗时、受影响行数、metadata lock 等待、并发读写影响、redo/undo、磁盘峰值和复制延迟。
3. 对大表增加索引、列定义修改和历史回填分别制定时间窗口、限速、暂停业务写入策略及失败处置步骤。
4. 对无法证明低影响的 ALTER，优先选择明确算法并让不支持的操作失败；若最低版本不支持所需算法，则应先调整最低版本策略或采用经验证的在线 schema change 流程，不能静默退化为 COPY。
5. 对 MySQL DDL 隐式提交的迁移，逐条设计“执行到中途断连”的人工恢复手册；Runner 留下 running/failed 时，禁止直接删除 ledger 记录后盲目重跑。
6. 所有 SQL migration 内容一旦可能被任何环境应用即视为不可变；后续调整使用新的 forward-only revision，并同步更新 manifest/checksum 与恢复文档。

### 14.4 当前结论

- 原有 12 条 manifest revision 已完成静态 DDL 分类；2026-11-16 两条新增迁移另见后续专项记录。
- 尚无本轮证据证明这些 DDL 已在生产规模数据副本完成算法、锁、耗时和磁盘峰值演练。
- CI 临时 MySQL 的 migration 成功，只能证明该测试数据与该 CI MySQL 配置下可执行，不能替代生产规模演练。
- 本节不修改任何已登记 SQL migration，也不改变其 SHA-256；未对生产或外部数据库执行任何操作。
- **上线门禁保持阻断**，直到每条高风险 DDL 有可复核的副本演练记录及失败恢复方案。


## 15. Runtime 权限边界与旧数据库引导入口复核（2026-11-16）

### 15.1 已确认的安全边界

- `app/bootstrap/lifespan.py` 启动先执行只读 `verify_schema_revision` 与 ORM schema drift 检查，之后才调用 `init_db()`；当前 lifespan 中未见调用 `create_database()` 或 `Base.metadata.create_all()`。
- `app/core/database.py` 的旧兼容入口 `create_tables()` 已明确抛出异常，提示使用独立 Migration Runner；该入口本身不会执行 DDL。
- `app/db/migrations/runner.py` 的 `apply_migrations()` 强制要求显式传入独立迁移 DSN 与应用 DSN，检查数据库名、MySQL endpoint 和用户名不同；并在单一物理连接持有 GET_LOCK 直到 RELEASE_LOCK。systemd CLI 从只读凭据文件读取这两个值，手工/CI CLI 才使用环境变量。
- `tests/test_mysql_runtime_privileges.py` 在 GitHub Actions loopback 临时 MySQL 中创建专用 runtime 用户，仅授予目标 schema 的 SELECT/INSERT/UPDATE/DELETE；验证管理员 bootstrap、两个 Worker 并发首次初始化、重复初始化，以及 CREATE/ALTER/CREATE INDEX/DROP 被拒绝。

### 15.2 尚未封闭的旧入口

`app/db/database.py` 仍保留 `create_database()`。它直接使用 `settings.SQLALCHEMY_DATABASE_URI` 建立无默认库连接并执行 `CREATE DATABASE IF NOT EXISTS`。这意味着如果任何脚本、CLI、测试或未来启动流程误调用该 helper，应用运行账号就必须拥有数据库级 CREATE 权限，违背“运行账号 DML-only”的部署原则。

当前确认 lifespan 没有调用该 helper，但本轮无法据此证明全仓库不存在其它调用点。**在全仓库调用点核查完成之前，不得给应用运行账号授予 CREATE DATABASE，也不得把此 helper 视为受支持的生产 provisioning 入口。**

建议后续将数据库创建责任明确交给独立 provisioning 身份/运维流程；在调用点核查后，再决定删除该 helper 或将其改为显式要求独立 provisioning DSN。不得简单把应用 DSN 继续用于 provisioning。

### 15.3 权限测试覆盖边界

当前真实 MySQL 权限测试有意验证的是预置 `users` 表上的管理员初始化路径和 DDL 拒绝边界。它没有覆盖所有 ORM 模型表，也没有执行完整 lifespan、Scheduler、Telegram、CAP recovery、点击队列、Outbox worker、第三方上报扫描器等路径。

因此测试通过只能证明当前 fixture 和所测 SQL 路径可用，不能证明部署账号拥有完整且最小化的生产权限。下一步应从所有运行时 SQL / ORM 操作构建权限矩阵，在完整 schema 上以 runtime 用户逐条执行关键路径，并验证：
- 业务表仅有必要的 SELECT/INSERT/UPDATE/DELETE；
- 不具备 CREATE/ALTER/DROP/INDEX/REFERENCES/TRIGGER/EVENT/CREATE ROUTINE 等 schema/对象管理权限；
- Scheduler、Telegram、Outbox、CAP 恢复与所有 API 启动路径在相同权限下工作；
- 迁移账号仅在受控 migration job 中使用，不进入 API、Scheduler、Telegram 或常驻 Worker 环境变量。

### 15.4 Migration Runner 的身份检查不是 GRANT 验证

Runner 当前检查迁移账号与应用账号用户名不同、目标数据库和 endpoint 相同。这是身份分离的必要条件，但**不是数据库授权证明**：代码未对实际 `SHOW GRANTS` 或等价授权状态建立完整断言。迁移账号实际具备哪些 DDL 权限、runtime 账号是否存在全局/角色继承权限，仍须由部署前权限审计与真实 MySQL 测试确认。

生产部署验收必须保存两个账号的授权清单（脱敏），核验无全局通配授权、无意外角色继承，并验证 runtime 用户无法执行任何 schema DDL。迁移账号的 DDL 权限应限制在目标 schema 和迁移窗口内；不应因 Runner 使用独立用户名就直接判定权限隔离合格。

### 15.5 当前状态

- Lifespan 启动顺序和只读 schema gate：代码已确认。
- 旧 `create_tables()`：已 fail closed。
- 旧 `create_database()`：仍存在；全仓调用点审计未完成。
- Runtime 权限测试：真实 MySQL fixture 覆盖有限路径；完整业务路径权限矩阵未完成。
- Migration / runtime 账号真实 GRANT 审计：未完成。
- 本节仅记录代码审查事实和上线门禁；没有连接生产数据库，也没有执行任何生产授权变更。

## 16. 运行入口追踪与最新 CI 复核（2026-11-16）

### 16.1 本轮核验范围

本轮在 PR 分支当前 HEAD `1198ac6adf0ad24b2a9dca55debb9e4e7b9ba61f` 复核以下文件：

- `app/main.py`：FastAPI 组装根，生产入口为 `app.main:app`，绑定 `app.bootstrap.lifespan.lifespan`；文件中未发现调用 `create_database()`、`create_tables()` 或 `Base.metadata.create_all()`。
- `app/bootstrap/lifespan.py`：启动先执行只读 schema revision / ORM drift gate，再执行 `init_db()`；当前启动流程不调用数据库创建 helper。
- `gunicorn.conf.py` 与 `app/core/uvicorn_worker.py`：检查了 API / Scheduler Gunicorn 进程入口与 Worker 装配，未发现调用数据库创建 helper。
- `app/core/database.py`：`create_tables()` 仍为 fail-closed 兼容入口。
- `app/db/database.py`：`create_database()` 仍保留并直接使用应用 DSN 执行数据库级 CREATE。

以上是对实际生产装配入口的核验，不等于已逐个读取 548 个 Python 文件并完成全仓调用图。当前仍不能作出“全仓无调用点”的结论；尤其部署脚本、外部运维脚本、测试工具和动态导入路径还需要继续排查。

### 16.2 Runtime MySQL 权限测试的具体边界

复核 `tests/test_mysql_runtime_privileges.py` 后，确认当前测试：

- 在隔离 MySQL 中创建临时 schema 和专用用户；
- 仅对目标 schema 授予 SELECT、INSERT、UPDATE、DELETE；
- 通过预置的 `users` 表验证管理员初始化、两个 Worker 首次启动竞争和重复初始化；
- 以 runtime 用户执行 CREATE TABLE、ALTER TABLE、CREATE INDEX、DROP TABLE，确认被拒绝。

当前测试**没有**直接以 runtime 用户尝试 `CREATE DATABASE`，也没有覆盖所有业务表和所有常驻任务路径；没有将 `SHOW GRANTS` / 角色继承状态作为一份完整权限快照进行断言。因此它不能代替部署前全局权限与角色审计。

后续测试扩展应至少补齐：

1. runtime 用户尝试 `CREATE DATABASE`，确认失败且目标 schema 外也无建库能力；
2. 读取并规范化 runtime 用户实际授权，检查全局权限、角色授予及默认角色，不只依赖 fixture 中预期的 GRANT 语句；
3. 在完整 migration schema 上，以 runtime 用户执行关键 API、Scheduler、Telegram、CAP recovery、点击队列和 Outbox 任务的代表性读写路径；
4. 逐项确认不需要的 CREATE、ALTER、DROP、INDEX、REFERENCES、TRIGGER、EVENT、CREATE ROUTINE 等权限均不可用。

### 16.3 最新 CI 结果

通过分支 Actions runs 列表复核，PR HEAD `1198ac6adf0ad24b2a9dca55debb9e4e7b9ba61f` 对应 Run **43787078201**，状态为 completed / success：

- Backend job：成功；安装依赖、Python compile、unit tests 均成功；
- Frontend job：成功；npm ci、dependency advisory report、lint、build、Playwright mock API E2E 均成功；
- 本次运行没有发现仍在执行的 job。

运行链接：https://github.com/Helong0511/Platform/actions/runs/43787078201

该 CI 结果只证明当前自动化任务在隔离环境中通过，不代表生产账号 GRANT、生产级 Migration DDL 演练、完整业务权限矩阵或所有上线门禁已通过。

### 16.4 当前处置结论

- 生产 API / Scheduler 装配入口未发现调用旧数据库创建 helper；但全仓、部署脚本和动态调用路径仍未全部排除。
- 暂不删除或改写 `create_database()`，避免在调用图未完整前破坏可能存在的受控 provisioning 流程；该 helper 不得作为应用运行账号可用的生产入口。
- 不得给 runtime 用户授予 CREATE DATABASE；数据库创建应由独立 provisioning 身份或运维流程完成。
- 下一步优先完成全仓调用点追踪、runtime 的 CREATE DATABASE 拒绝测试、SHOW GRANTS / role 权限快照，以及完整业务路径权限矩阵。
- PR #1 继续保持 Open / Draft；本轮不合并、不部署，也未连接生产数据库或执行生产授权变更。



## 17. Runtime DDL 权限测试与最新分支复核（2026-11-16）

### 17.1 最新提交 CI

- PR 分支 HEAD：`38b36c7a4ade231aa1e14b9b6cefcd1257e7ffbe`。
- CI Run #1798（Run ID `43788892106`）：completed / success。
- Backend 与 Frontend Job 均成功；前端 npm ci、依赖 Advisory 报告、Lint、Build、Playwright Mock API E2E 成功；后端 Python compile 与 unit tests 成功。
- 运行记录：https://github.com/Helong0511/Platform/actions/runs/43788892106
- 此 CI 仅证明隔离测试环境中的任务通过，不代表生产账号权限、生产数据规模 DDL 或完整业务路径已经验收。

### 17.2 Runtime 权限测试最新代码覆盖

复核当前 HEAD 的 `tests/test_mysql_runtime_privileges.py`，确认测试现在已包含以下实际断言：

- Runtime 用户仅获得目标 schema 的 SELECT、INSERT、UPDATE、DELETE。
- 使用不带 FOR 的 `SHOW GRANTS` 读取授权快照，检查只有预期的 USAGE 与目标 schema DML 授权；同时检查没有 GRANT OPTION。
- 使用 `CURRENT_ROLE()` 检查当前会话激活角色；该断言本身不能代替 `SHOW GRANTS` 对授予角色/mandatory roles 的检查。
- Runtime 用户执行 `CREATE DATABASE` 必须失败，错误码限定为 MySQL 1044 或 1142。
- Runtime 用户执行 CREATE TABLE、ALTER TABLE、CREATE INDEX、DROP TABLE 必须失败。
- 测试 finally 清理数据库级建库探针，避免权限回归时遗留测试数据库。

以上比早期仅验证 schema 内 DDL 拒绝的测试更完整；但它仍是一个临时用户、一个 schema 和有限 SQL 操作的权限边界测试，不是全量生产授权审计。

### 17.3 旧数据库创建 helper 的调用点状态

本轮重新检查了当前分支以下实际文件：

- `app/main.py`：生产 ASGI 组装入口使用 `app.bootstrap.lifespan.lifespan`。
- `app/bootstrap/lifespan.py`：先执行只读 schema revision / ORM drift gate，再调用管理员初始化；当前代码未见调用 `create_database()`、`create_tables()` 或 `Base.metadata.create_all()`。
- `gunicorn.conf.py`：检查 API / Scheduler Gunicorn 配置入口。
- `app/core/database.py`：`create_tables()` 为 fail-closed 兼容入口。
- `app/db/database.py`：旧 `create_database()` 名称暂时保留兼容，但已改为无条件抛出明确 `RuntimeError`；不再读取应用 DSN、不再创建 SQLAlchemy Engine、不再执行任何 SQL。旧 URL 解析 helper 与对应过时测试已删除。

本轮未在上述已检查的生产装配文件中发现旧 helper 的调用，但当前分支有 436 个 `app/**/*.py` 文件；本轮没有逐一读取全部 Python 文件，也没有穷尽测试、运维脚本、动态导入和外部部署脚本。因此**仍不能声称全仓库不存在调用点**。GitHub 代码搜索接口检索的是默认分支，不能将其无结果当作当前 PR 分支全量搜索证据。

处置与后续核查：

1. 不得向 API / Scheduler / 常驻 Worker 的 runtime 账号授予 CREATE DATABASE。
2. 旧 `create_database()` 入口现已 fail-closed；任何遗留调用会立即失败，不可能通过应用 DSN 建库。
3. 数据库创建必须由独立 provisioning 身份/运维流程完成；不得将应用 DSN 复用为 provisioning DSN。
4. 仍需继续完成全仓调用点核查，以定位并移除/改写遗留调用，避免启动或任务因旧调用而失败。
5. 后续调用图应覆盖 app、tests、scripts、部署配置、CI workflow、文档命令和动态导入路径，并记录检索范围与结果。

### 17.4 本轮结论

- 最新 HEAD 的 CI Run #1798 全部成功。
- Runtime 测试已经显式覆盖 CREATE DATABASE 拒绝与授权快照；早期文档中“尚未直接测试 CREATE DATABASE”的描述应以本节当前代码状态为准。
- 生产 ASGI / Lifespan / Gunicorn 装配入口已复核，未见旧数据库创建 helper 被调用。
- 全仓调用点扫描仍未完成；不得把局部入口检查升级为“全仓无调用点”结论。
- 未连接生产数据库、未执行生产授权变更、未运行生产 DDL；PR #1 继续保持 Open / Draft，不合并 main、不部署。


## 18. 旧数据库创建入口 fail-closed 修复（2026-11-16）

### 18.1 修复内容

- `app/db/database.py` 保留旧 `create_database()` 函数名，避免未识别的外部调用在导入阶段直接失败。
- 函数现在无条件抛出明确的 `RuntimeError`，不读取 `SQLALCHEMY_DATABASE_URI`，不创建 SQLAlchemy Engine，不执行 SQL。
- 删除仅服务于旧建库流程的 URL 解析 helper，避免保留无生产用途的引导逻辑。
- 将 `tests/test_database_bootstrap_url.py` 改为 fail-closed 回归测试，断言旧入口必须拒绝执行。
- 此防线是纵深防御：即使未来误将旧 helper 接回 Lifespan、Scheduler 或 Worker，也不能使用应用数据库身份执行 CREATE DATABASE。

### 18.2 当前验证边界

- 本次已检查 ASGI / Lifespan、Gunicorn 配置、Scheduler 初始化、CAP Recovery / 点击批处理任务、Telegram 同步数据库模块、Migration CLI 与 Runner 的关键入口。
- 在已读取的生产入口文件中未发现 `create_database()` 的直接调用；但尚未逐一读取全部 436 个 app Python 文件、全部 111 个 tests Python 文件及部署/外部运维脚本，因此全仓调用点清单仍未完成。
- 新增的 fail-closed 单测尚待本次提交对应 CI 运行确认；不得提前声称测试已通过。
- 生产数据库授权和实际 provisioning 流程未被本次代码变更触及。

### 18.3 后续动作

1. 等待本次提交 CI，检查新增测试和完整 Backend / Frontend 检查。
2. 继续以当前 PR HEAD 为基准，扫描剩余 app / tests 文件及部署配置中的旧 helper 导入/调用。
3. 对 Scheduler、Outbox、CAP Recovery、Telegram 和外部回传路径建立操作级 SQL 权限矩阵；区分只读、DML、锁/事务操作与 DDL。
4. PR #1 继续保持 Open / Draft，不合并 main、不部署。


## 2026-11-16 新增迁移：第三方上报随机租约令牌

- Revision：`20261116_third_party_report_random_lease_token`
- 新增列：`third_party_report_logs.lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL`，追加到表尾。
- 新增 CHECK：非空令牌必须为 32 位小写十六进制，且必须同时有 `report_start_time`。
- 旧行不回填令牌；旧行的 `lease_token` 保持 NULL，由下一次原子认领生成新的随机令牌。
- 该迁移依赖 2026-11-14 手动重试预算与平台二进制排序规则迁移；既有迁移 SQL 与 checksum 不得修改。
- 表尾新增列可在 MySQL 8.0.29+ 争取 INSTANT ADD COLUMN；CHECK 约束验证、8.0.16–8.0.28 DDL 算法仍须在目标版本副本实测。
- 部署时先停止并排空旧版 API、Scheduler、Outbox Worker，再执行 migration runner，最后启动全部新版进程；禁止新旧 Worker 混跑。
- 截至本次审计，尚未在生产等价数据规模上执行迁移；必须记录 DDL 耗时、metadata lock、并发 DML、磁盘峰值与恢复演练结果。


## 2026-11-16 新增迁移：转发队列独立租约 fencing

- Revision：`20261116_postback_forward_queue_lease_fencing`。该迁移只作用于 `postback_forward_queue`，与第三方上报日志的随机租约迁移相互独立。
- 在 `postback_forward_queue` 增加可空 `lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin` 与 `lease_expires_at DATETIME(6)`；CHECK 要求两列同时为空或同时有效。旧记录不回填，首次领取时生成 128-bit 随机令牌。
- `next_retry_time` 只承担业务重试调度，不再被改写为租约到期时间。Worker 领取条件、续租、成功删除、失败退避和超限删除均使用独立 token 与数据库时钟进行条件更新。
- HTTP 客户端设置 60 秒总请求 deadline，队列租约为 300 秒，给连接/处理和最终状态提交留出余量；仍不能排除进程长时间暂停、网络层已发出请求后租约过期等情形。
- fencing 只能防止旧 Worker 覆盖新 Worker 的队列状态，不能撤销已经发出的外部 HTTP 副作用；Exactly-once 仍需下游幂等键或接收端去重。
- 上线顺序：停止并排空旧版 Scheduler/Worker，执行迁移，再启动新版进程；禁止新旧 Worker 混跑。迁移 DDL 算法、metadata lock、数据规模影响仍须在目标 MySQL 版本副本演练。



## 19. 2026-11-18 Migration 身份边界复核与文档校正

### 19.1 最新隔离 CI 证据

- PR HEAD：`b6f51ce63595250b120a09bc0a21d39c460e2f84`。
- Run ID：`44233598397`，Backend / Frontend 均 completed / success。
- Backend：**730 passed、1 skipped、1 warning**；其中真实隔离 MySQL 的 Migration Runner 测试、Runtime 权限测试均实际执行并通过。
- Migration Runner 集成测试覆盖：顺序执行与重复 apply 幂等、GET_LOCK 互斥、部分 DDL 失败后拒绝自动重跑、错误同名 ledger 拒绝执行、迁移/应用 DSN 用户名分离检查、目标数据库与 endpoint 检查、只读 status、身份作用域 CHECK 约束真实执行。
- Runtime 权限测试当前代码已经覆盖：SHOW GRANTS 快照、CURRENT_ROLE()、CREATE DATABASE 拒绝，以及 CREATE TABLE / ALTER / CREATE INDEX / DROP 拒绝。早期第 16.2 节关于“尚未直接测试 CREATE DATABASE”的描述已过时，应以第 17 节和当前测试源码为准。
- CI 运行链接：https://github.com/Helong0511/Platform/actions/runs/44233598397
- 本次仅复核隔离 CI 与 GitHub 源码；未连接生产数据库、未执行生产授权或 DDL。

### 19.2 新发现：DSN 用户名不同不等于 MySQL 有效身份不同

当前 `_ensure_distinct_database_account()` 比较 migration DSN 与 application DSN 的用户名、数据库名和 endpoint；它没有在两条实际连接上读取并比较 `CURRENT_USER()`，也没有核验代理认证后的有效授权身份。

MySQL 官方手册说明，Proxy User 认证可以让外部连接用户以另一个被代理用户的权限执行操作；`USER()` 与 `CURRENT_USER()` 可能不同，后者反映服务器用于权限检查的账号：
- https://dev.mysql.com/doc/refman/8.0/en/proxy-users.html
- https://dev.mysql.com/doc/refman/8.0/en/information-functions.html

因此，两个 DSN 即使配置了不同的用户名，也不能单凭字符串比较证明最终生效的 MySQL 权限主体不同。若部署启用了 Proxy User / 外部认证映射，可能出现两个连接身份映射到同一有效授权账号的情况。

**风险等级：P2（部署身份隔离强化项；在使用代理认证的环境中升级为部署阻断项）。**

建议后续改进：
1. Runner 分别建立 migration 与 application DSN 的实际连接，读取 `USER()`、`CURRENT_USER()`、`CURRENT_ROLE()` 和 `@@proxy_user`，拒绝两个连接的有效 `CURRENT_USER()` 相同或代理身份不符合部署策略。
2. 对两个账号分别留存脱敏后的 `SHOW GRANTS` / 角色快照；明确区分账号身份校验与权限最小化校验。
3. 增加隔离 MySQL 代理映射测试（若 CI MySQL 未启用所需认证插件，则将其列为专项测试环境，而不能假称现有 CI 已覆盖）。
4. Migration 账号仍须由部署流程证明仅具备目标 schema 所需 DDL/DML 权限；Runtime 账号须在完整 schema 上通过关键业务读写路径并拒绝全部不需要的 DDL 权限。

当前不应将此发现描述为已被利用或已造成越权；它是 Runner 现有 DSN 身份检查的覆盖边界。第 15.4 节关于 Runner 不验证实际 GRANT 的说明继续有效。

### 19.3 Runner / Manifest 静态复核结论

- Manifest 当前登记 **14 条**迁移；校验 revision 顺序、文件路径、文件集合、SHA-256、依赖前置关系，并拒绝未登记 SQL 文件。
- Ledger 校验拒绝重复 revision、重复/不连续 execution_order、未知 revision、非 applied 状态、checksum 漂移及非 manifest 前缀历史。
- Runner 使用单一物理连接持有 GET_LOCK 至 RELEASE_LOCK；每条 migration 先持久化 running，再逐条执行 SQL，失败时记录 failed 或保留 running 墓碑，禁止对部分 DDL 自动猜测重试。
- MySQL 真实集成测试证明了上述若干核心路径在 CI 临时 MySQL 上工作；不代表已完成目标环境的完整 migration / backup / restore / rollback 演练。
- Runner 对 ledger CHECK 表达式目前采用关键片段核验，而不是对规范化后的完整表达式做严格等价比较。Python ledger 校验仍对 revision、checksum、status 和 execution_order 执行独立检查；但物理 CHECK 表达式完整性仍可进一步加强，建议后续增加“同名但逻辑被放宽”的错误 ledger 结构测试。

### 19.4 仍然阻断生产迁移的事项

1. 逐条高风险 DDL 在目标 MySQL 精确版本、接近生产数据量的隔离副本中实测算法、metadata lock、耗时、redo/undo、磁盘峰值和复制延迟。
2. 完整备份恢复、逐 DDL 中断重跑、应用兼容回滚、schema/data diff 演练。
3. Runtime 账号在完整 schema 上的 API、Scheduler、Telegram、CAP、点击队列、Outbox 等关键路径权限矩阵。
4. Migration / Runtime 实际账号的脱敏 GRANT、默认角色、mandatory roles、代理映射审计。
5. 全仓库调用点与外部部署脚本核查；旧 `create_database()` 已 fail-closed，但尚不能声称所有外部/动态调用点均已排除。

PR #1 继续 Open / Draft；本轮没有合并 main、没有部署，也没有连接生产资源。


## 20. 2026-11-18 新增 CHECK 约束迁移的结构核验缺口

复核两条 2026-11-16 新增租约迁移：

- `20261116_postback_forward_queue_lease_fencing.sql`
- `20261116_third_party_report_random_lease_token.sql`

发现两条脚本在创建 CHECK 约束前，均通过 `information_schema.TABLE_CONSTRAINTS` 检查同名约束是否存在；若同名约束已存在就跳过创建。最终验证也只确认约束名称与类型存在，没有验证 `CHECK_CONSTRAINTS.CHECK_CLAUSE` 的逻辑内容，也没有确认 `ENFORCED='YES'`。

因此，同名但表达式被错误放宽的 CHECK，或未强制执行的约束，可能被迁移脚本误认为成功并写入 applied ledger。当前 MySQL 8.0.16+ 对 CHECK 的强制执行能力已由 Runner 版本门禁约束，但这不能替代对具体约束对象的核验。

**风险等级：P2（数据库完整性纵深防御）。** 暂无证据表明现有 CI / 生产表中存在被篡改约束；这是迁移脚本对既有同名约束的校验不足。

处置原则：
1. 不修改已登记、已执行迁移的 SQL 文件或 SHA-256，避免破坏不可变迁移历史。
2. 增加后续独立迁移/部署前 schema verifier：分别读取两个表的 CHECK_CONSTRAINTS.CHECK_CLAUSE 和 TABLE_CONSTRAINTS.ENFORCED，验证完整逻辑，而不只匹配名称。
3. 对同名错误表达式或 ENFORCED=NO 必须 fail closed；不得自动 DROP / 重建约束，因为这可能触发表重建或锁表。
4. 新增真实 MySQL 回归测试：预先创建同名但逻辑被放宽的 CHECK、以及未强制约束场景，确认 verifier 在执行任何业务迁移前拒绝继续。
5. 当前 CI 的身份作用域 CHECK 测试确实插入非法行并确认错误码 3819；它不覆盖上述两条租约 CHECK 的同名错误结构场景。

## 21. 2026-11-19：Outbox 串行批次与 Scheduler 锁预算复核（更新旧结论）

> 本节替代本文件早期关于 Outbox 每批 20 条、调度锁 300/360 秒的历史结论。应以当前 `main` 源码为准。

### 21.1 当前实现

- `process_third_party_report_outbox_task()` 明确调用 `process_postback_report_outbox(batch_size=3)`，不是 20 条。
- `send_third_party_report()` 默认每轮最多 3 次请求，单次请求由 `asyncio.wait_for` 限制总墙钟时长为 60 秒；指数退避为 1 秒和 2 秒。
- 单条事件纯网络预算为 3 × 60 + 1 + 2 = 183 秒；每批 3 条串行处理，纯网络预算为 549 秒。此值不包括数据库操作、凭据解析、状态持久化、通知和调度开销，不是实测总耗时上界。
- 单条 Outbox 发送租约为 300 秒；每次请求前校验/续租随机 fencing token 和数据库时钟，旧 Worker 不能覆盖新 Worker 的持久化状态。
- `_task_lock_timeout_seconds()` 对第三方 Report Outbox 设置 900 秒；`_execute_task_with_lock_internal()` 将 Redis TTL 设置为该值加 60 秒，即 960 秒。
- Redis 不可用时当前锁模块会回退为仅依赖 MySQL 行锁；该降级路径仍需多实例故障注入验证。

### 21.2 当前审计结论

当前已配置纯网络预算 549 秒、MySQL 调度锁 900 秒、Redis 锁 960 秒，未发现确定性的固定 TTL 小于预设 HTTP 网络预算这一配置错误。与旧版每批 20 条/默认 300 秒的结论相比，当前实现已经降低批次大小并为 Outbox 设置专属锁预算。

原测试注释中的 540 秒漏算了每条事件的 1+2 秒重试退避；精确纯网络预算应为 549 秒。900 秒与 549 秒之间有 351 秒配置余量，但不能据此证明数据库或运行时开销一定小于该余量。

### 21.3 仍需生产前验证

1. Redis 故障/恢复时多 Scheduler 实例并发触发，以及 Redis 锁 TTL 到期、旧任务仍运行时的交错故障注入。
2. Worker 被 SIGKILL、事件循环阻塞、数据库连接池耗尽、数据库锁等待等情况下的批次时长与租约接管行为。
3. 生产 MySQL/Redis 版本、连接池容量和真实流量下的任务 P95/P99、Outbox oldest-due age、租约丢失率和积压恢复时间。
4. 如未来增加批次大小、请求次数或 HTTP deadline，必须重新计算总预算；必要时引入批次 wall-clock deadline 和带 fencing token 的可续租调度锁。

现有 `test_outbox_scheduler_lock_budget_exceeds_bounded_batch_http_budget` 验证 MySQL 锁预算为 900 秒；`test_http_total_deadline_is_shorter_than_report_lease` 和慢速持续回包取消测试验证单次 HTTP 总时限。现有测试尚未直接验证 Redis 锁 960 秒的真实多实例过期交错场景。

本节为源码与现有测试的静态复核，不代表已完成生产压力测试、真实第三方 API 验证或生产故障演练。

## 22. 2026-11-18：Migration Runner 实际认证身份复核已实现

> 本节更新第 19.2 节的状态。历史发现仍保留，但“Runner 尚未读取实际 CURRENT_USER()”这一旧结论已被本节的代码修复取代。

### 20.1 已完成的代码修复

- 新增 `_ensure_connected_database_account_separation()`，不再只依赖 DSN 中配置的用户名。
- `apply_migrations()` 和 `read_migration_status()` 在迁移连接建立后，额外使用 application DSN 建立真实 MySQL 连接。
- 分别读取两条连接的 `CURRENT_USER()` 和 `DATABASE()`；若有效授权账号相同、身份无法确认或实际数据库不同，则 fail closed。
- 静态 DSN 检查仍保留：同一 MySQL endpoint、同一数据库名、不同配置用户名。实际连接检查是额外防线，不替代 endpoint / schema 校验。
- 应用身份连接在 `finally` 中 dispose；迁移连接仍由原 Runner 持有，从获取 GET_LOCK 到释放锁期间不更换物理连接。
- 该修复没有声称已完成账号最小权限审计：Runner 仍未将 `SHOW GRANTS`、`CURRENT_ROLE()`、mandatory roles、`@@proxy_user` 或完整代理映射策略纳入自动化断言。

### 20.2 CI 真实 MySQL 验证

Run #1986（2026-11-18，提交 `a5575428f312ef272e031aad6e1914ca79676053`）已成功：

- Backend：**732 passed、1 skipped、1 warning**，27.07 秒。
- Frontend：Lint、Build、Playwright Mock API Browser E2E 均通过。
- Migration Runner 的真实 MySQL 测试通过，包括顺序执行、幂等、部分 DDL 失败保护、只读 status 和数据库端点拒绝测试。
- CI MySQL service 创建独立的 `platform_application_runtime` 账号；每个随机测试库由 root 测试连接单独授权给该账号，使 Runner 的 application DSN 确实连接到另一个服务端账号，而不是只做字符串断言。
- Run #1986 验证的是提交 `a557542`；之后增加的临时授权撤销清理尚需最新 HEAD CI 再次验证，不得把 #1986 误记为最新 HEAD 的检查结果。

### 20.3 尚未关闭的上线事项

1. 通过脱敏的 `SHOW GRANTS`、`CURRENT_ROLE()`、mandatory roles 与代理身份快照，分别审计 migration / runtime 账号的实际授权范围。
2. 在完整 schema 上验证 runtime 用户拒绝全部不需要的 DDL，并通过 API、Scheduler、Worker、Outbox、CAP Recovery、Telegram 等真实关键路径权限矩阵。
3. 评估部署是否允许 Proxy User / 外部认证映射；若允许，应将 `USER()`、`CURRENT_ROLE()`、`@@proxy_user` 与代理配置纳入部署核验。
4. 在目标 MySQL 版本和近生产规模数据副本上完成 migration DDL、metadata lock、磁盘峰值、备份恢复与中断恢复演练。

**验收结论：**“不同 DSN 用户名可能映射到同一有效授权账号”的代码层缺口已修复并通过隔离 MySQL CI；数据库授权最小化、角色/代理配置审计及生产级迁移演练仍未完成，不能因此解除上线阻断。


## 23. 2026-11-18：Migration Runner 测试中的 Runtime 最小权限边界

- 复核发现此前 Migration Runner MySQL 集成测试为验证应用连接身份，在随机测试库上给 `platform_application_runtime` 授予了 `ALL PRIVILEGES`。该授权仅发生于 GitHub Actions 临时 MySQL，但会使测试无法证明 runtime 身份在迁移目标库上不具备 DDL 权限。
- 已将随机测试库授权收紧为仅 `SELECT`。Migration Runner 仍使用 CI 管理员/迁移连接执行 DDL；应用 DSN 只用于服务端身份和数据库选择校验。
- 在真实 MySQL 集成测试中新增 runtime 身份断言：验证 `CURRENT_USER()`、`DATABASE()` 和 SELECT 可用，并验证 CREATE TABLE、ALTER TABLE、CREATE INDEX、DROP TABLE 均以权限错误拒绝。
- 本项修复仅证明 CI 临时 MySQL 中该随机 schema 的授权边界；不等于生产账号 `SHOW GRANTS`、mandatory roles、代理用户映射或全局权限审计已完成。生产部署仍须保存脱敏授权快照，并在完整业务 schema 上执行 runtime 权限矩阵。
- 本次不连接生产数据库、不修改生产授权、不合并 PR、不部署。


## 24. 2026-11-18：CI 审计工作流与主线安全工作流分离

- 主线当前保留安全配置检查工作流；完整 Backend/MySQL/Redis/Frontend/Playwright 验收使用独立的 `Full Audit CI` 工作流，避免安全修复提交覆盖完整回归能力。
- 两套工作流均不连接生产资源；完整审计使用 GitHub Actions 临时 MySQL/Redis 服务。

## 25. 生产 DDL 预检硬门槛（2026-11-18）

生产执行任何既有大表 migration 前，必须先在与生产 MySQL 小版本、表结构、数据量和索引规模尽可能一致的隔离副本完成演练，并记录：实际 DDL 算法、metadata lock 等待、执行耗时、磁盘峰值、redo/undo 增长、复制延迟和业务写入影响。不得仅依据 CI 临时数据库的通过结果放行生产 DDL。

以下操作默认列为高风险并要求人工签核：既有大表 ADD/MODIFY COLUMN、ADD/DROP INDEX、ADD CHECK、历史数据 UPDATE 回填、字符集/排序规则变更。若要求 INSTANT/INPLACE，必须显式验证目标 MySQL 版本是否支持；不能接受静默退化到 COPY。

当前重点高风险 migration：event_key 回填及唯一索引、third_party_report_outbox 多列/索引、PII retention 索引、identity scope 多列/复合索引、platform binary collation、postback/third-party lease 字段。失败或部分执行后的 running/failed ledger 状态必须人工核验后才能继续。

CI 证明的是隔离测试正确性；生产放行还需要真实规模 DDL 演练、备份恢复验证和变更窗口/回滚方案。

## 12. Migration Ledger CHECK 约束语义核验（2026-11-18）

- Runner 不再仅凭 information_schema.CHECK_CONSTRAINTS 中的约束名称、ENFORCED 标记和 SQL 文本片段判断约束有效。
- 物理结构检查后，Runner 在同一 MySQL 连接中通过 SAVEPOINT 执行四类临时 INSERT 探针：非法状态、非法 SHA-256、零 execution_order、与 status 不一致的 applied 状态字段。
- 每个探针必须由 MySQL CHECK 约束错误码 3819 拒绝；成功插入、其它错误码或无法回滚均 fail closed。
- 每个探针均回滚到 SAVEPOINT，不留下账本记录；执行序号接近 UNSIGNED INT 上限、无法安全分配探针序号时拒绝继续。
- 新增真实 MySQL 回归测试：构造字段、索引和 CHECK 名称均匹配，但每个 CHECK 都通过 OR 1=1 变成恒真的账本表；Runner 必须拒绝该表且不能执行后续 migration SQL。
- 该验证仅证明 ledger CHECK 约束实际拒绝本组非法状态；不替代对 ledger 之外业务表的 schema drift、外键、触发器、数据一致性和真实生产备份恢复演练。

## 26. 2026-11-19：应用启动 Schema Drift 的 CHECK 语义核验

### 26.1 已修复的问题

此前 `_schema_metadata_drift()` 对 ORM CHECK 约束只比较名称。若数据库存在同名但表达式被放宽的约束（例如 `CHECK (value <> '' OR 1=1)`），名称集合仍相同，启动 gate 会误判为一致。

当前修复：
- 将 ORM CheckConstraint 的名称和表达式与数据库 Inspector 返回值逐项比较。
- 规范化表达式中的空白、大小写和标识符反引号，并仅移除完整包裹表达式的冗余外层括号。
- MySQL Inspector 可能为字符串字面量补充 `_utf8mb4` 等字符集 introducer；该标记不改变字面量值，规范化时会在单引号字面量前移除，避免把 `label <> ''` 与 `label <> _utf8mb4''` 误判为 drift。真正的表达式差异（例如 `OR 1=1`）仍会保留并被检测。
- MySQL 下额外读取 `information_schema.TABLE_CONSTRAINTS.ENFORCED`；预期约束不存在或不是 `YES` 时，报告 drift 并阻止应用启动。
- 新增 SQLite 单元回归：同名 CHECK 被 `OR 1=1` 放宽必须检测为 drift。
- 新增真实 MySQL 集成回归：同名、被放宽且 `NOT ENFORCED` 的 CHECK 必须同时报告表达式不一致和未强制执行；修复为正确表达式并 ENFORCED 后 drift 清零。

### 26.2 边界与后续工作

此修复只增强 CHECK 表达式及 MySQL 强制执行状态检查。结合截至 2026-11-19 的后续提交，当前 ORM drift gate 已覆盖列 DEFAULT / ON UPDATE、显式 AUTO_INCREMENT、generated column 及表达式、INVISIBLE 列、显式列级字符集/排序规则，以及主键、索引、唯一约束、外键和 CHECK 约束。

当前仍需单独评估：
- 表 ENGINE、分区；
- 索引前缀长度、索引排序方向、索引级可见性及表达式索引；
- ORM 未显式声明 charset/collation 时继承的表/库默认值；当前 gate 不猜测默认值；
- CHECK 表达式语义等价形式可能因 MySQL/SQLAlchemy 反射格式不同而出现保守误报；遇到误报应补充明确的规范化/版本适配，不得简单退回名称匹配。

本次没有自动修改数据库约束，也没有执行生产 DDL。真实 MySQL 测试仅在 GitHub Actions loopback 临时实例运行；发布前仍需对目标环境执行只读结构核验和迁移演练。

## 27. 2026-11-19：Migration Runner 独立迁移账号最小权限真实 MySQL 验证

新增真实 MySQL 集成测试，使用随机临时迁移账号和随机目标 schema，账号授权严格限定在 `目标库.*`：

- 允许权限：`SELECT`、`INSERT`、`UPDATE`、`CREATE`、`ALTER`、`INDEX`。
- 使用真正的 `apply_migrations()` 和独立 application DSN 执行三条自定义迁移，覆盖建表、ledger 写入/更新、业务 INSERT/UPDATE、ALTER TABLE ADD COLUMN、CREATE INDEX 和 ALTER TABLE DROP INDEX。
- 第二次执行必须返回空计划，验证 ledger 读取和幂等路径同样可用。
- 通过 `SHOW GRANTS` 和 `CURRENT_ROLE()` 检查实际授权：不允许全局权限、额外 schema 授权、活动角色或 GRANT OPTION。
- 负向验证拒绝 `DELETE`、`DROP TABLE`、`CREATE DATABASE`、修改目标 schema 外表，以及自行执行 `GRANT`。
- 测试使用 GitHub Actions loopback 临时 MySQL；随机迁移账号、随机 schema 和跨 schema 探针均在 `finally` 清理，不连接或修改生产授权。

**权限边界说明：** 这是当前 manifest SQL 操作集合推导出的候选最小权限，并由隔离 MySQL 测试验证 Runner 现有路径所需权限。它不代表所有未来 migration 都天然兼容；每新增一种 SQL 操作，都必须重新审查权限需求。生产部署仍需核验真实 `SHOW GRANTS`、mandatory roles、proxy user/外部认证映射及目标 MySQL 版本行为。不得给迁移账号授予全局 `ALL PRIVILEGES`、`DROP`、`DELETE`、`GRANT OPTION` 或用户管理权限来绕过失败。


## 28. 2026-11-19：Schema Drift 补充核验 MySQL AUTO_INCREMENT

启动时只读 schema drift 检查新增 MySQL 列属性核验：仅对 ORM 明确声明 `Column.autoincrement=True` 的列，读取 `information_schema.COLUMNS.EXTRA` 并核验实际列是否具有 `AUTO_INCREMENT`。SQLAlchemy 的 `autoincrement='auto'` 是方言 DDL 默认策略，不能单独证明既有迁移或外部建表必须具备该属性；因此不把默认推断升级为启动阻断条件。缺失或多出的自增属性会进入 `column_attribute_mismatches`，使应用启动门禁拒绝不一致的 schema。

边界说明：

- 仅 MySQL 方言执行该项检查；SQLite 等测试方言返回空的列属性差异。
- SQLAlchemy 的 Python 端 `default` / `onupdate` 不等同于数据库列属性，不能据此推断服务器 DEFAULT 或 ON UPDATE。
- 本项不自动修复数据库，不执行 DDL；真实 MySQL 集成测试只在 GitHub Actions loopback 临时实例中创建和清理随机测试库。
- DEFAULT、ON UPDATE、生成列、索引前缀/排序方向/可见性/表达式、ENGINE 和分区仍需单独设计并验证，不能因为 AUTO_INCREMENT 检查通过而认为 Schema Drift 已完整覆盖。

官方依据：MySQL 8.0 `INFORMATION_SCHEMA.COLUMNS.EXTRA` 对 `auto_increment`、`on update CURRENT_TIMESTAMP` 和生成列属性提供可查询信息；SQLAlchemy 的 MySQL 方言文档明确说明 `Column.server_onupdate` 本身不会生成 MySQL 的 `ON UPDATE CURRENT_TIMESTAMP` 子句。


## 29. 2026-11-19：MySQL 列级字符集与排序规则漂移检查

PR #47 在现有批量 `information_schema.COLUMNS` 查询中增加 `CHARACTER_SET_NAME` 和 `COLLATION_NAME`，不增加逐列查询。

- 仅当 ORM 的字符串列类型显式声明 collation 时才比较；预期字符集依据 MySQL collation 命名规则从名称前缀确定，例如 `utf8mb4_bin` 对应 `utf8mb4`、`ascii_bin` 对应 `ascii`。
- 真实 MySQL 集成测试分别覆盖 `utf8mb4_bin` 与 `ascii_bin`：数据库被改成大小写/重音不敏感 collation 时必须报告 drift；修正列级定义后差异清零。
- 列级差异记录在 `column_collation_mismatches`，属于确认的 schema drift，会阻止只读启动 Schema Gate；不会自动 ALTER。
- ORM 未显式指定 collation 时，不推断数据库/表默认值，避免将继承默认值误报为显式要求。
- 现有表级 `mysql_charset` / `mysql_collate` 检查保持不变。

官方依据：
- MySQL `INFORMATION_SCHEMA.COLUMNS` 提供字符列的 `CHARACTER_SET_NAME` 和 `COLLATION_NAME`：https://dev.mysql.com/doc/refman/8.0/en/information-schema-columns-table.html
- MySQL collation 名称通常以其字符集名称开头，`_ci` 表示大小写不敏感、`_bin` 表示二进制排序规则：https://dev.mysql.com/doc/refman/8.0/en/charset-collation-names.html
- 列级 CHARACTER SET / COLLATE 的定义语义：https://dev.mysql.com/doc/refman/8.0/en/charset-column.html


## 30. 2026-11-19：正式 SQL 基线的 MySQL 表级字符集/排序规则契约

- `sql/platform.sql` 中 41 张表显式声明表级字符集或排序规则；其中 `utf8mb4_0900_ai_ci` 与 `utf8mb4_unicode_ci` 必须分别保留。两个未显式声明表级选项的安全日志表继续继承数据库默认值，不作推断。
- 新增 `app/db/schema_contract.py`，只登记同时存在于完整 SQL 基线且由 ORM 映射的表。迁移创建但不在完整基线中的表不猜测默认规则；SQL 基线中未被 ORM 映射的归档表也不进入 ORM Schema Gate。
- 启动 Schema Gate 将正式基线契约与 ORM 显式 `mysql_charset` / `mysql_collate` 合并核验；表级字符集/排序规则读取通过 `information_schema.TABLES` 与 `information_schema.COLLATIONS` 按 schema 批量完成，不再对每张表单独查询。
- 表级差异进入 `table_option_mismatches` 并阻止启动；此检查只读，不执行 ALTER。真实 MySQL 回归测试覆盖错误排序规则被拒绝、修正后漂移清零。
- 更新 `sql/platform.sql` 的表级选项时，必须同步更新 `app/db/schema_contract.py` 并运行真实 MySQL Schema Gate 测试。对未显式声明的规则继续保持不推断原则。
- `cap_reservations` 与 `short_link_click_sync_batches` 是迁移创建的 ORM 表，不在当前完整 SQL 基线 43 张表中；`ad_data_archive` 与 `clicks_archive` 在 SQL 基线中但没有 ORM 映射。后续需单独决定是否把迁移创建表纳入完整基线，不得在本项检查中误报。


## 31. 2026-11-19：独立增量 migration 表的 MySQL 字符集/排序规则契约

PR #48 后续补齐了两张未纳入 `sql/platform.sql` 完整基线、但由 ORM 映射且有明确建表 migration 的账本表：

- `cap_reservations`：`sql/migrations/20261111_cap_reservation_ledger.sql` 明确声明 `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci`。
- `short_link_click_sync_batches`：`sql/migrations/20261110_short_link_click_sync_idempotency.sql` 明确声明相同的表级字符集与排序规则。

实现采用独立的 `MIGRATION_MYSQL_TABLE_OPTIONS`，不把增量 migration 的表伪装成完整 SQL 基线表，也不改变原有 `BASELINE_MYSQL_TABLE_OPTIONS` 的语义。Schema Gate 将两份显式契约合并进入同一批量 `information_schema.TABLES` 查询；只报告漂移，不自动执行 DDL。

真实 MySQL 集成测试分别创建两张错误排序规则的临时表，验证两张表均报告 `utf8mb4_unicode_ci` 与实际 `utf8mb4_0900_ai_ci` 的差异；ALTER 修正后必须清零。测试仅允许 GitHub Actions loopback 临时 MySQL，并在 finally 清理随机测试库。

维护规则：新增由 migration 创建的 ORM 表时，如 DDL 明确声明表级 charset/collation，应同步登记到 `MIGRATION_MYSQL_TABLE_OPTIONS`；未显式声明时继续不推断。若未来将这些表并入 `sql/platform.sql`，应迁移契约归属并保持实际排序规则不变。


## 32. 2026-11-19：短链接点击刷盘账本的服务器默认时间契约

`short_link_click_sync_batches.created_at` 的增量 migration 明确声明 `DEFAULT CURRENT_TIMESTAMP`。ORM 保留应用层 `default=get_app_now_naive`，并同步声明 `server_default=text("CURRENT_TIMESTAMP")`，使数据库直接写入与 ORM metadata 对服务器默认值的描述一致。Schema Gate 因此能够核验该列的服务器默认值，而不再因 ORM 未声明 server default 而跳过此项检查。

新增回归测试核验账本 5 个字段、`batch_id` 主键、两个复合索引及 `created_at` 的 server default。该变更不修改 migration DDL、不执行数据库变更；既有数据不受影响。


## 33. 2026-11-19：MySQL 索引属性漂移检查

Schema Gate 除索引名称和列顺序外，额外读取 MySQL `information_schema.STATISTICS` 的 key-part 元数据，核验 ORM 显式声明的普通列索引是否出现前缀索引、降序 key part、非预期索引方法、函数 key part 或不可见索引。元数据按 schema 和表集合批量读取，避免为每个索引单独查询。

当前 ORM 中的索引均为普通列索引；对于尚未支持安全等价判断的 ORM 函数表达式，不推断其语义一致，而是报告为不可自动验证。该检查只读，不会自动修改索引。真实 MySQL 集成测试覆盖同名同列但前缀长度不同、降序及 invisible 的漂移，并验证修正后告警清除。

官方字段语义以 MySQL 8.0 `INFORMATION_SCHEMA.STATISTICS` 为准；后续新增索引选项时，必须同步扩展 ORM 期望值解析和真实 MySQL 测试。


## 34. 2026-11-19：MySQL 外键引用 schema 漂移检查

外键结构比较除本地列、引用表/列及 ON DELETE / ON UPDATE 行为外，还必须核验被引用表所属 schema。MySQL 允许跨数据库引用；若两个数据库存在同名表，仅比较表名和列名会把错误目标误判为一致，可能造成数据完整性约束落在错误的业务库上。

Schema Gate 将 ORM 引用目标 schema 与 SQLAlchemy Inspector 返回的 `referred_schema` 纳入外键签名。对 MySQL 未显式写 schema 的 ORM 引用，按当前连接数据库解析默认 schema；实际元数据缺省时也使用同一默认值，避免同库引用产生空值/显式库名差异。其他数据库继续保留各自 Inspector 的 schema 语义。

新增真实 MySQL 集成测试：在两个临时数据库中创建同名父表，让子表错误引用另一个数据库；必须报告 `foreign_key_mismatches`。将外键改为 ORM 指定的数据库后，外键漂移必须清零。测试仅允许 GitHub Actions loopback 临时 MySQL，并在 finally 删除两个随机测试库。

约束名称不作为本项语义签名：名称不同不会改变引用目标或级联行为；若后续迁移流程依赖固定约束名，应另设命名契约，而不能混同为外键关系语义。

官方依据：
- MySQL `INFORMATION_SCHEMA.KEY_COLUMN_USAGE` 提供本地列、引用 schema/table/column 和复合键顺序：https://dev.mysql.com/doc/refman/8.0/en/information-schema-key-column-usage-table.html
- MySQL `INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS` 提供约束名称及 ON UPDATE / ON DELETE 规则：https://dev.mysql.com/doc/refman/8.0/en/information-schema-referential-constraints-table.html
- SQLAlchemy Inspector `get_foreign_keys()` 返回 `referred_schema`、引用表和列等反射信息：https://docs.sqlalchemy.org/en/14/core/reflection.html


## 35. 2026-11-21：当前 main 的 Migration Runner 与部署入口复核

本节以 GitHub `main` 提交 `4f0d14f761af7fe4eb097d5c72404aaa469918e6` 为审计基线；本节不是生产数据库执行记录。

### 35.1 当前 manifest 与执行器状态

- **历史快照（2026-11-21，main SHA `4f0d14f761af7fe4eb097d5c72404aaa469918e6`）**：当时 `app/db/migrations/manifest.py` 登记 **18 条**增量 revision，最后三条为：
  - `20261120_telegram_postback_approval_audit`
  - `20261121_postback_pending_dedupe`
  - `20261121_postback_pending_queue_guard`
- 迁移文件集合必须与 manifest 完全一致；每个 revision 的 SQL 文件以 SHA-256 固定，路径必须严格匹配 revision，依赖必须指向更早 revision。未登记 SQL、缺失文件、checksum 漂移和非法依赖均拒绝执行。
- Runner 只接受显式 `mysql+aiomysql` 迁移 DSN；CLI 在 systemd 下从 `CREDENTIALS_DIRECTORY/migration-database-url` 与 `application-database-url` 读取，在手工/CI 下才兼容显式环境变量。要求应用与迁移 DSN 指向同一 MySQL endpoint/database，但认证账号不同，并进一步比较服务端 `CURRENT_USER()`。
- Runner 要求 MySQL 8.0.16 或更高版本、utf8mb4 session；通过同一物理连接持有数据库级 `GET_LOCK`，直到 `RELEASE_LOCK`。每个 revision 先持久化 `running`，再逐语句执行；成功后置为 `applied`。
- MySQL DDL 隐式提交，出现 `running` / `failed` 时必须人工核验实际 schema 后恢复；Runner 不做猜测性自动重跑。Ledger 的字段、索引、CHECK 约束及 CHECK 实际拒绝非法写入的行为均有结构/语义校验。
- `validate` 是离线检查；`status` 是只读 ledger 检查；`apply` 才会执行 DDL。三者不能互相替代。

### 35.2 systemd 发布链路的 main 基线缺口（本节复核时）

已直接检查当前两个 unit 文件：

- `systemd/Platform-backend.service` 的启动命令是 Gunicorn；其 `ExecStartPre` 仅创建/设置日志目录和文件，没有调用 Migration Runner。
- `systemd/Platform-scheduler.service` 同样只启动 Gunicorn；其 `After=` 包含 backend service，但没有依赖独立 migration oneshot service。
- 上述结论描述本节复核时的 main 基线，不代表后续分支已自动生效。PR `fix/systemd-migration-gate-2026-11-21` 正在补入独立 oneshot unit、Backend/Scheduler 的 `Requires` + `After`、隔离 OS 用户及 root-only 凭据文件；具体设计和部署步骤见本文件第 36 节。只有该 PR 合并、unit 安装并完成目标 Ubuntu 验收后，才能将此缺口标记关闭。
- 不得简单让 API 运行账号获得 CREATE/ALTER/DROP 权限，也不得把迁移密码写入命令行或 Git 跟踪文件。迁移 unit 的 OS 身份、LoadCredential 源文件权限、systemd ordering、超时、失败告警和审计日志必须经 CI 与目标主机验证。

### 35.3 当前启动行为与权限边界

- `app/db/migrations/gate.py::verify_schema_revision()` 只读取 ledger，要求 ledger 全部为 applied、revision/checksum/execution_order 构成 manifest 连续前缀，并且没有 pending revision；缺失或异常时拒绝启动。
- FastAPI lifespan 在数据库初始化阶段执行只读 revision gate 与 ORM schema drift 检查；漂移会阻止 Worker 启动。该 Gate 不会自动创建表或修复 schema。
- `app/db/database.py::create_database()` 与 `app/core/database.py::create_tables()` 当前均为 fail-closed 兼容函数；它们被误调用时会抛错，不会执行 CREATE DATABASE 或 `Base.metadata.create_all()`。但全仓调用点与动态入口仍需完成最终穷尽搜索。
- lifespan 仍调用 `init_db()` 做默认管理员存在性检查/初始化；这属于业务数据初始化，不是 schema migration。发布前应确认管理员初始化配置、密码来源、并发唯一性和最小权限，不应将它误认为 migration Runner 的职责。
- Scheduler Worker 另有任务配置同步流程；其失败会阻止调度 Worker 就绪。需在部署演练中确认 API 与 Scheduler 的职责边界、任务同步幂等性及单实例约束。

### 35.4 当前 CI 证据与证据边界

- `main` 的提交 SHA：`4f0d14f761af7fe4eb097d5c72404aaa469918e6`。
- Full Audit CI：[Run 44887408836](https://github.com/Helong0511/Platform/actions/runs/44887408836)，结论 success。
- Emergency Security CI：[Run 44887408854](https://github.com/Helong0511/Platform/actions/runs/44887408854)，结论 success。
- CI 成功只证明该 SHA 在隔离测试环境中的自动检查结果；不代表已对生产数据库执行该历史快照中的迁移，也不代表生产数据备份恢复、目标版本 DDL 算法、真实大表锁等待或故障恢复已演练。

### 35.5 仍然有效的上线阻断项

- **公开仓库凭据文件仍被 Git 跟踪**：当前 main tree 仍包含 `keys/private_key.pem`、`nginx/btfrx.online/client.btfrx.online.key`、`secrets/gam-23347342743.json`、`secrets/gam-23348711678.json`；Git tree 对应 mode 均为 `100644`。本次没有读取这些文件内容。必须由凭据所有者先轮换/吊销，完成仓库外运行时迁移与线上验证，再移除跟踪并规划公开历史清理；仅增加 .gitignore 不会移除已跟踪对象。
- **生产 DDL 风险尚未关闭**：Runner 最低版本为 MySQL 8.0.16；部分 migration 使用 `ADD COLUMN ... AFTER ...`。必须在与目标 MySQL 小版本、表结构、数据量和索引规模相符的隔离副本验证实际 DDL 算法、耗时、metadata lock、磁盘峰值和复制延迟。不得仅凭 CI 临时库通过就直接在生产大表执行。
- **目标 Ubuntu 的迁移门禁安装与验收尚未完成**：PR #88 提交了独立 unit、Backend/Scheduler 强依赖和 LoadCredential 配置；合并后仍须在目标主机安装 unit、创建专用用户、配置凭据/ACL 并完成 systemd 启动失败演练，才能关闭此项。
- **分支保护尚无可验证证据**：必须在 GitHub 设置并验证 main 的 PR 审核、必需 CI、禁止 force-push、禁止删除规则。
- **生产备份恢复与故障恢复尚未演练**：至少完成全量备份恢复、迁移中断后的人工核验/forward-fix、应用回滚兼容性和恢复点记录。
- **目标环境实测尚未完成**：尚未连接生产服务器/数据库；目标 MySQL 版本、sql_mode、账号授权、字符集、现有 schema revision 和真实数据规模均需在授权的隔离/生产发布流程中核验。

结论：当前 Migration Runner 具备较完整的安全执行机制和隔离 CI 证据，但仓库仍不能据此标记为生产上线就绪。以上阻断项关闭前，不执行生产 migration、不删除仍在使用的密钥文件、不清理公开历史。


## 36. 2026-11-21：systemd Migration Runner 强制依赖设计

当前服务文件已纳入独立迁移 unit 设计（以 PR `fix/systemd-migration-gate-2026-11-21` 为准）：

- `Platform-migrate.service` 使用独立 `platform-migrator` OS 用户，`Type=oneshot`、`RemainAfterExit=yes`；依次运行离线 `validate`、数据库 `apply`、只读 `status`。
- Backend 和 Scheduler 对迁移 unit 使用 `Requires=` + `After=`。缺少迁移 unit、凭据文件或迁移失败时，业务服务 fail-closed。
- 迁移与应用 DSN 分别放在 root-only `/etc/platform/migration-database-url` 和 `/etc/platform/application-database-url`，由 systemd `LoadCredential=` 注入只读凭据目录；不使用 `EnvironmentFile` 或环境变量传递密码，CLI 直接读取 credential 文件。迁移服务只读加载 `app/`、`sql/migrations/`、`venv/`，不获得项目密钥目录访问权，也不加载应用 `.env` 或读取 JWT/RSA/TLS 密钥。Backend/Scheduler 仍加载其它非数据库应用配置，但通过 `UnsetEnvironment` 清除 `DATABASE_URL` / `SQLALCHEMY_DATABASE_URI`，由同一 LoadCredential 文件提供数据库连接。
- 迁移服务的 `RuntimeDirectory` 工作目录与 `PYTHONPATH` 分离，避免 Pydantic Settings 从应用工作目录意外加载完整 `.env`。
- 每次部署需停止 API/Scheduler，更新代码后使用 `systemctl restart Platform-migrate.service`（oneshot 已 active 时不能只用 start），成功后再重启 Backend，最后启动 Scheduler。
- 安装 ACL、独立用户、root-only LoadCredential 源文件、首次启动、发布顺序和失败恢复步骤详见 `docs/DEPLOYMENT_READINESS_RUNBOOK_2026-11.md` 第 36 节。

CI 负责验证 unit 文件契约、CLI credential 读取与文档一致性；无论 PR 是否合并，都不代表目标 Ubuntu 已安装 unit、已验证 ACL/凭据权限或已执行数据库迁移。


## 37. 2026-11-21：第三方上报 event_key 大表分批回填与续跑

### 37.1 为什么要改

历史 revision `20261110_third_party_report_event_idempotency` 的 SQL 文件包含单条全表 `UPDATE ... WHERE event_key IS NULL`。一次性执行会形成一个很大的 InnoDB DML 事务，行锁、undo/redo、复制延迟和故障恢复时间随表规模增长。之前的 MySQL 集成测试只证明小规模结果正确，不能证明大表安全。

### 37.2 Runner 的专用处理

- 原 SQL 文件没有修改，SHA-256 仍为 `57c865bea2818b1923260838a9594a6043a0892081c7d68085794f79092f1c26`，避免破坏已经登记的 checksum。
- Manifest 为该 revision 显式登记 `backfill_handler=third_party_report_event_key`。未知 handler 会在离线 manifest 校验阶段被拒绝。
- Runner 只在 SQL 文件中唯一匹配到原始 event_key UPDATE 时，才以专用处理器替代该条全表 UPDATE；零匹配或多匹配均拒绝执行。
- 专用处理器先读取 `MIN(id)`，按主键升序每批最多 **1000 行**，使用 `id > last_id AND id <= upper_id` 更新，每批独立提交；已完成的非空 event_key 会跳过。重启时从最小主键重新扫描，已提交批次不会重复写入。
- 除 NULL 外，也会修复空字符串 event_key；这与迁移 SQL 的缺失值检查条件一致。
- Runner 现在会真正读取并验证 SQL 中的缺失键与重复键 SELECT 结果。仍有 NULL/空值或重复 event_key 时，在后续 NOT NULL/唯一索引 DDL 前 fail closed。

### 37.3 中断与 ledger 状态

- 只有该 revision 的显式分批 handler 可以在 ledger 中保留末尾唯一的 `running` 状态，并由下一次 `apply` 安全续跑；执行顺序、checksum、manifest 前缀仍必须完全一致。
- 普通迁移的 `running`、所有 `failed`、多个 running、running 后还有 applied、checksum 漂移仍然拒绝自动重跑。
- `status` 命令会显示 `RESUMABLE` 并以非零状态码退出，明确提示该记录尚未完成；只有 `apply` 对该特定 handler 有续跑权限。批次中断后先确认所有写入方已停止，再重新执行 Migration Runner。普通 running/failed 仍显示人工 DDL 核验阻断。
- 如果检测到重复事件键，Runner 保留 running。必须先人工核验并修复重复数据，再执行 `apply`；不要手工删除 ledger 行或改 checksum。

### 37.4 运行边界与证据

- 发布时必须停止 Backend、Scheduler 以及所有可能写入 `third_party_report_logs` 的外部任务。systemd 的 Requires/After 只约束仓库内服务，不能自动停止外部写入方。
- **只能通过 Migration Runner 执行该迁移**。直接在 MySQL 客户端执行原 SQL 文件会绕过专用 handler，重新变成一次性全表 UPDATE。
- 该优化降低 DML 单批事务和锁持有范围，但不消除后续 `ALTER TABLE ... NOT NULL` 与唯一索引构建的 metadata lock、磁盘峰值和复制延迟风险；必须在等价数据量的隔离副本上测量后再确定发布窗口。
- Full Audit 新增真实 MySQL 集成测试：2500 行、每 500 行模拟中断、确认 1000 行已提交、再次 apply 完成续跑，并验证空字符串修复、ViewContent 不含 conversion_id、event_key 唯一及重复键修复后续跑。另有独立测试验证重复键会在唯一索引 DDL 前被阻断。
- CI 的 2500 行数据只是恢复语义测试，不是生产容量/耗时基准；生产数据规模未知，不能据此宣称大表 DDL 已完成验收。

结论：本次修复解决了大表回填单事务和中断后无法续跑的问题；真实生产数据规模、索引构建、metadata lock、备份恢复仍需隔离演练。


## 2026-11-22 补充：DDL Metadata Lock 与 InnoDB 行锁等待预算

- Migration Runner 的 GET_LOCK 超时仅控制多个 Runner 之间的互斥锁等待，不控制 ALTER TABLE 等 DDL 对表 metadata lock 的等待。
- 当前 Runner 在获得 GET_LOCK 后、执行 ledger/业务 DDL 前，将当前专用连接的 SESSION lock_wait_timeout 与 innodb_lock_wait_timeout 均设置为 30 秒，并通过 @@SESSION 读取核验。
- 任一变量设置/核验失败时 fail-closed，不继续执行 DDL；该设置仅作用于迁移连接，不污染应用连接池。
- 30 秒限制的是等待锁的时间，不是 DDL 执行时长。已获得锁后的大表扫描、索引创建、数据回填、磁盘峰值和复制延迟仍需在目标 MySQL 版本及生产等价数据量副本演练。
- 若特定迁移确需更长锁等待，必须在代码、测试、变更审批和本手册中同步明确预算；不得依赖 MySQL 默认超长 metadata lock 等待时间。

## 2026-11-27：Offer 历史 PO 币种未知归因

该行为已合并到 revision：`20261127_offer_payout_currency`，确保存量标记与币种列创建在同一迁移中完成。

- 新增 PO 币种列时，历史 Offer 行先得到 USD 占位值；同一迁移紧接着将当时所有存量行标记为 `legacy_unknown`。该默认值只满足新数据兜底，不能证明历史 PO 金额原本就是 USD。
- 该 UPDATE 不修改 `payout` 或 `affiliate_payout` 金额。迁移必须在 Backend/Scheduler 停止期间执行；业务服务恢复后新建 Offer 才会使用 `USD / system_fallback_usd` 默认来源。
- `payout_currency='USD'` 且 `payout_currency_source='legacy_unknown'` 时，USD 只是占位值，不得用于历史金额归因、扣减或下游 PO 比较。实时 Postback 对此类 Offer fail-closed，管理员需依据合同、上游结算单等可信凭证确认币种后配置。
- 新建 Offer 未配置币种时仍按 `USD / system_fallback_usd` 兜底；管理员明确配置时记录 `manual_config`。修改其他 Offer 字段不得顺带清除 `legacy_unknown`。
- 管理员可先用以下只读查询盘点待确认 Offer：

```sql
SELECT id, offer_name, payout, affiliate_payout,
       payout_currency, payout_currency_source
FROM offers
WHERE payout_currency_source = 'legacy_unknown'
ORDER BY id;
```

- 对历史转化记录的币种归因必须独立处理；确认 Offer 当前配置币种，不代表可以回写或重算历史 Postback、扣减日志和转发记录。
- 隔离 MySQL 集成测试验证同一迁移把存量 Offer 标为 `legacy_unknown`、原 PO 金额保持不变，并验证迁移后新建 Offer 仍为 `USD / system_fallback_usd`；扣减单元测试验证 `legacy_unknown` Offer 在金额决策前拒绝处理。CI 未通过前不得将这些测试描述为已验证。


## 2026-12-03：旧库只读 Schema Inventory（诊断阶段）

新增只读诊断入口：

```bash
python -m app.db.migrations inspect
```

- 使用 systemd `LoadCredential` 提供的 `application-database-url`；手工环境使用 `DATABASE_URL` / `SQLALCHEMY_DATABASE_URI`。不会读取高权限 `MIGRATION_DATABASE_URL`。
- 只接受明确指定数据库名的 MySQL DSN。连接会设置后续事务为 READ ONLY，再读取 `information_schema` 中的表、视图、列、索引、主键/唯一键/外键/CHECK 约束，以及服务端版本、字符集、排序规则和 migration ledger 是否存在。
- 输出稳定 SHA-256 schema fingerprint。指纹包括结构元数据（包括列默认值），但不会明文输出列默认值或 DSN；InnoDB 的 `TABLE_ROWS`、`DATA_LENGTH`、`INDEX_LENGTH` 等易变估算值不参与指纹。
- `TABLE_ROWS` 只是 InnoDB 估算，不是精确业务行数；本命令不读取业务表记录，也不验证 migration 文件历史、数据约束或应用兼容性。
- 该命令不创建 ledger、不执行 DDL/DML、不 adoption baseline、不调用 `apply`。其指纹只能作为人工 schema 对照材料，不能单独作为旧库接管审批依据。
- 若要诊断生产库，先由 DBA 确认应用账号具备所需的只读元数据可见性；优先在只读副本执行。将完整 JSON 输出按内部敏感数据管理，不要提交公开 issue 或粘贴到公开日志。

**禁止事项仍然有效：**旧库没有 ledger 时不得直接运行 `apply`；不得用 `sql/platform.sql` 覆盖现有库；baseline adoption 必须另行设计、审核、测试并经过明确人工批准。


## 2026-12-03 补充：只读 inspect 的 migration ledger 状态审计

python -m app.db.migrations inspect 除 ledger 是否存在及记录数外，还会读取账本记录并与当前 manifest 做只读比对，输出 ledger_audit：

- missing：账本表不存在；旧库不得直接运行 apply。
- empty：账本表存在但没有记录；不代表历史迁移已执行。
- valid_prefix_pending：账本记录是 checksum 正确的连续 manifest 前缀，但仍有 revision 待执行；仍不能据此认定物理 schema 与目标版本一致。
- current：账本记录与 manifest 完整匹配且无待执行 revision；这仍只验证 migration 历史，不验证物理 schema。
- checksum_drift、non_contiguous_history、incomplete_revision、invalid：历史校验失败，必须人工核验；不得自动修复或继续迁移。
- unreadable：账本结构或只读账号权限不兼容；inspect 保留结构盘点结果，但 ledger 结论为阻断。

审计读取 revision/checksum/status/execution_order 等字段，不写账本、不运行历史 SQL。若账本表结构与 Runner 当前版本不兼容，会返回 unreadable，不会尝试 ALTER 或重建。

**重要边界：**current 不是 schema adoption，也不是物理结构无漂移证明。当前仓库尚无经过人工审阅、逐 revision 验证的旧生产 schema baseline 定义；因此 inspect 不能自动判定历史 DDL 已执行，也不能自动 adoption。只有在独立的基线规范、生产等价副本验证和审批完成后，才可实现受控 adoption。


## 2026-12-03 补充：视图定义指纹与诊断账号权限边界

只读 inspect 会输出不含连接凭据的 endpoint host/port，并对视图定义计算 SHA-256 摘要，避免将完整 VIEW_DEFINITION 原文暴露到诊断结果。若至少一个视图定义不可见，输出 `view_definitions_complete=false` 并附带警告；应使用仅具备必要只读权限（包括 SHOW VIEW）的诊断账号重新采集。

当前 fingerprint 范围包括表、列、索引、约束、CHECK 与视图定义摘要。**触发器、存储过程、函数和事件定义不在当前指纹范围内**；该指纹不能单独作为旧生产库 baseline adoption 的依据。不要为了读取触发器元数据而给诊断账号授予 TRIGGER 权限，因为该权限允许修改触发器，不符合只读诊断原则。


## 2026-12-03 补充：inspect 输出不可授权 baseline adoption

只读 inspect 的 JSON 明确返回：

- `fingerprint_scope`：当前指纹实际覆盖的元数据类型；
- `physical_schema_match_verified=false`：inspect 不会将当前物理 schema 判定为与 migration 历史等价；
- `baseline_adoption_eligible=false`：只读 inventory 输出本身永远不能授权 adoption。

这三个字段是刻意 fail-closed 的边界。即使 `ledger_audit.state=current` 且 fingerprint 可重复，也不代表 triggers/routines/functions/events 等未覆盖对象已核验，更不代表逐条历史 DDL 已验证。只有后续独立 adoption 工具读取人工批准的完整 baseline、验证数据库身份与 fingerprint、校验连续 manifest prefix 并取得审批参数后，才可能执行仅写 ledger 的 adoption。


视图完整性检查会将 `information_schema.TABLES` 中可见的 VIEW 数量与 `information_schema.VIEWS` 返回的定义摘要数量逐一核对；缺少行或定义摘要为 NULL 均标记 `view_definitions_complete=false`，不会因空结果集合而误报完整。

## 20. Schema Inspect 必须使用独立只读凭据（2026-12-04）

`python -m app.db.migrations inspect` 仅用于旧库只读盘点，不得复用应用运行账号或迁移账号。CLI 现在只接受独立的 `SCHEMA_INSPECT_DATABASE_URL`，systemd 环境优先从 `LoadCredential` 文件 `schema-inspection-database-url` 读取；缺少该凭据时直接退出，不回退到 `DATABASE_URL` 或 `SQLALCHEMY_DATABASE_URI`。

建议该账号仅授予目标 schema 所需的 `SELECT` 以及读取 `information_schema` 所需的元数据可见权限；根据实际需要单独核验 `SHOW VIEW`、触发器、例程和事件定义的可见性。不要授予 INSERT、UPDATE、DELETE、CREATE、ALTER、DROP、TRIGGER、EVENT 或例程管理权限。注意：MySQL `information_schema` 会按账号权限过滤对象，命令输出中的 `extended_object_visibility_verified=false` 仍是硬阻断，不能仅凭 inspect 成功或 fingerprint 存在执行 baseline adoption。

示例（仅示意，凭据应通过受控文件注入，不要把真实密码写入 shell 历史）：

```bash
export SCHEMA_INSPECT_DATABASE_URL='mysql+asyncmy://<schema_inspector>:<password>@<db-host>:3306/platform?charset=utf8mb4'
python -m app.db.migrations inspect
```

本次修复的回归测试明确验证：即使 `DATABASE_URL` 与 `SQLALCHEMY_DATABASE_URI` 已设置，缺少专用只读诊断 DSN 时 inspect 仍返回配置错误，不会使用应用账号连接。CI 测试不代表生产账号权限已配置或元数据可见性已完整验证；Issue #332 的 baseline adoption 与旧生产库上线阻断继续有效。
