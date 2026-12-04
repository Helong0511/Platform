# Platform 发布门禁状态（2026-12-03）

> 本文件是发布门禁快照，不代表生产已部署。只记录可核验的仓库、CI 与外部验收证据；未取得的生产证据明确标记为未完成。

## 1. 当前代码基线

- `main` 当前 HEAD：`4db66973c696b563324dd25279257aaef187bb10`。
- PR #326 已于 2026-12-03 squash 合并；合并提交：`4db66973c696b563324dd25279257aaef187bb10`。
- PR #326 的 Full Audit CI 与 Emergency Security CI 在 PR head `5635f67489087924cad384922031f12b3dbda0a0` 全部通过。
- 合并后的 main push 工作流：Full Audit run `47033109745`、Emergency Security run `47033109748`。本快照生成时后端全量测试仍在运行；Emergency Security 后端测试仍在运行；前端与 Python 兼容性作业已通过。必须再次核验这两个 run 最终均 completed/success，不能把 PR head 通过等同于合并后 main CI 通过。
- PR #325 已合并：CPS advertiser 级 IPv4/IPv6/CIDR 入站 IP 白名单及拒绝来源审计。
- PR #326 新增真实 MySQL 8.0 / REPEATABLE READ 测试：两个独立 worker 并发 claim 同一 Outbox 仅一个成功；过期 lease 的旧 worker 无法 finalize，任务进入 unknown，不自动重发。它不证明真实下游投递、回执或生产对账已经验收。

## 2. P0 安全阻断：历史凭据暴露（Issue #143）

仍未完成生产验收。当前 Git tree 不包含已移除的历史敏感文件路径，不等于凭据泄露处置完成。

必须由凭据所有者按顺序完成并留存证据：
1. 确认 JWT RSA、TLS、GAM 服务账号凭据用途、所有消费者与依赖。
2. 部署新凭据并验证 API、Scheduler、报表服务及 TLS 外部握手。
3. 撤销旧凭据，验证旧 Token/旧 Key 失效。
4. 清理并验证完整 Git refs（branches/tags）、forks、CI artifacts、缓存和外部克隆的处置范围。
5. 全量复扫并记录审计结果。

不得在新凭据部署验证前重写历史；不得在聊天、Issue 或 PR 中提交秘密。当前没有生产 SSH、GCP IAM 或生产服务凭据访问证据，因此本项仍是 P0 阻断。

## 3. main 分支保护（Issue #226）

2026-12-03 读取 GitHub main Branch Protection API，返回：
- `protected=false`
- `protection.enabled=false`
- `required_status_checks.enforcement_level=off`
- 无必需状态检查。

因此目前可确认 main 没有服务端强制保护，不能仅凭 CI 绿色阻止绕过检查的直接推送。需要仓库管理员在 Settings → Rules → Rulesets 配置：
- 必须通过 Pull Request 合并；
- 必须通过 Full Audit CI 与 Emergency Security CI；
- 禁止 force push；
- 禁止删除 main。

配置后须由有管理权限的身份再次读取 API 验证。当前连接没有管理权限，不能代替仓库管理员完成配置。

## 4. CPS 财务闭环与 Retry Outbox（Issues #268、#285）

代码层已有 M:N Advertiser-Publisher 绑定、决策快照、双人审批、独立 Retry Outbox、fencing lease、凭据引用/版本、入站 IP 白名单与拒绝审计。

PR #326 的 MySQL 集成测试已合并，但仍需补足：
- Worker 在 claim 后、发起 HTTP 前、HTTP 成功后 DB commit 前崩溃的故障注入；
- 网络超时、迟到响应、认证轮换、目标 URL/参数模板漂移；
- 人工核实“未送达”证据与双人审批后再补发的完整状态机验收；
- 真实上下游逐笔核对 conversion、金额、币种、扣量规则、重复回调和拒绝回调；
- 生产数据库迁移、备份恢复、回滚与受控放量演练。

**生产 Retry Outbox Worker 必须继续保持关闭**，直到真实下游验收、对账及生产负责人批准完成。unknown 状态不得自动重发；不能把“审批通过”描述为“已经发出下游请求”。

## 5. 通用 Scheduler fencing（Issue #266）

当前调度器采用 MySQL 行锁与 Redis 辅助锁，使用 run_count 检查释放所有权；遇到陈旧运行记录时采取 fail-closed，拒绝仅凭超时自动抢占。这能降低误并发风险，但不等于完整 fencing。

仍需实现并验证：
- 数据库权威的单调递增 execution epoch / fencing token；
- 持久化 lease owner、token、heartbeat、lease expiry 与硬截止时间；
- 每次任务业务写入/外部副作用都验证当前 epoch，拒绝旧 worker 迟到写入；
- MySQL 多实例并发 claim、续租、过期恢复、旧 worker 迟到提交的集成测试；
- Redis 故障、网络分区、进程崩溃、数据库死锁和事务回滚故障注入。

在这些能力完成前，不应自动回收疑似仍在执行的任务锁，也不能宣称通用 Scheduler 已具备 fencing。

## 6. 其他上线阻断

- Issue #272：全站前端页面逐页验收未完成。关键页面已有测试不等于所有路由、权限、API、空状态、错误状态、分页竞态、移动端布局和危险操作均已验收。
- Issue #146：Postback event_name 历史 NULL/空白/冲突数据审计、来源裁决、幂等回填与约束收敛，需在生产只读副本核验。
- Issues #225、#261：Telegram 通知与通知队列迁移仍需多 Worker、重复/丢失、限流、重试、滚动升级和生产回填验收。
- 生产环境：未取得 Ubuntu 主机 systemd、Nginx、环境变量、MySQL/Redis、磁盘/内存、备份恢复、监控告警与回滚验证结果。
- 数据库迁移：需在生产等价副本验证旧 schema 升级、重复执行、中断恢复、回滚兼容及数据一致性。

## 7. 生产上线准入清单

上线前必须全部具备可核验结果：
1. JWT/TLS/GAM 轮换、运行时切换、旧凭据撤销和历史处置审计完成。
2. main Ruleset 已启用，PR 与必需 CI 检查由 GitHub 服务端强制执行。
3. 所有待发布 migration 在生产等价副本完成升级、重跑、中断恢复和回滚演练。
4. 数据库与 Redis 备份完成，并成功执行恢复演练。
5. CPS/Postback 真实上下游端到端测试、重复/超时/迟到回调处理、逐笔金额与币种对账完成。
6. Scheduler fencing 和关键通知链路通过多实例故障注入。
7. 全站前端关键业务页面按角色完成浏览器验收。
8. 最终发布 SHA 的 Full Audit CI 与 Emergency Security CI 均 completed/success。
9. 生产负责人批准维护窗口；部署后健康检查、业务冒烟、告警和回滚观察完成。

## 8. 发布结论

**状态：持续修复并合并 main；生产上线尚未完成。**

当前代码基线与 CI 只能证明仓库代码在指定隔离环境中的验证结果。P0 凭据轮换/撤销、main 分支保护、生产迁移与恢复演练、真实上下游财务对账、Scheduler fencing、全站前端验收及生产部署验证未全部完成前，不得宣称系统达到生产上线条件。


## 9. 2026-12-03 后续核验补记（PR #330 合并后）

本节追加记录本快照生成后的新证据；前文第 1 节的旧 main SHA 与旧 run ID 保留为历史快照，不再代表当前 HEAD。

### 9.1 当前 main 与合并后 CI

- 当前 main HEAD：`73387d400447757471296b9149612cf1c8e50a36`。
- PR #330（`fix(migrations): block automatic ledger bootstrap on legacy databases`）已 squash 合并；合并后 main push 的 Full Audit run `47042786513` 与 Emergency Security run `47042786318` 均已完成。
- Full Audit：backend、frontend、Python 3.10 / 3.11 / 3.13 Telegram dependency compatibility、Python 3.13 password hash compatibility，全部 completed/success。
- Emergency Security：Backend security configuration tests、Frontend lint and build，全部 completed/success。
- PR #330 的关键保护：生产默认完整 manifest 路径下，如果目标库已有业务 BASE TABLE 但没有 `platform_schema_migrations`，Runner 在创建账本之前 fail closed；真实 MySQL 8.0 集成测试验证不会创建 ledger、不会执行待测 migration，且旧业务数据仍保留。

### 9.2 Migration P0 的真实完成边界

PR #330 只关闭了“旧业务库缺少账本时自动创建空账本并重放全部历史 migration”这一危险路径。它**没有**完成 Issue #329 描述的全部目标：

- 尚无只读 schema inventory / fingerprint 命令，不能据此识别旧库已包含哪些 migration 结果。
- 尚无经过结构逐项比对、人工批准、连续 manifest 前缀约束及审计证据的 baseline adoption 命令。
- 已有 ledger 的历史记录仍需与实际物理 schema 对照；当前 status 的 ledger current 结论不等于物理 schema 已验证。
- 生产旧库诊断、生产等价副本 DDL 演练、备份恢复和中断恢复仍未取得证据。

因此 Issue #329 的“安全阻断”已有代码与 CI 证据，但旧库安全接管/升级的完整验收仍未完成；不得因为 Issue 已关闭或 PR 已合并就解除生产迁移门禁。任何旧库仍禁止直接运行 `apply`，也禁止使用包含 DROP 操作的 `sql/platform.sql` 覆盖。

### 9.3 发布结论更新

- 仓库当前 main 的两条合并后 CI 已全绿。
- 生产上线状态不变：仍未取得生产 SSH 执行证据、生产 schema 只读诊断、备份恢复演练、凭据轮换撤销、main Ruleset 强制保护、CPS 真实下游对账、Scheduler fencing 与全站前端验收证据。
- **结论：代码基线继续前进，生产上线仍被阻断。**


## 10. 2026-12-03 后续核验补记（PR #333、#334）

本节更新当前证据；前述旧 SHA/run ID 均保留为历史记录。

### 10.1 当前 main 基线与 CI

- 当前 main HEAD：`cdc99b4d6e55548ecc7edb15dedeb2caf72104e5`（PR #334 合并提交）。
- PR #333 已合并：只读 MySQL schema inventory、稳定 schema fingerprint、只读 inspect CLI 与真实 MySQL 结构只读测试。
- PR #334 已合并：inspect 同时读取并审计现有 migration ledger 历史；缺失/空账本、有效连续前缀、checksum 漂移、非连续历史、running/failed、不可读取等状态分类并 fail closed。
- PR #334 合并后 main push：Full Audit run `47047024557`、Emergency Security run `47047024562` 均已 completed/success。
- Full Audit：backend、frontend、Python 3.10 / 3.11 / 3.13 Telegram dependency compatibility、Python 3.13 password hash compatibility 均成功。
- Emergency Security：backend security configuration tests、frontend lint/build 均成功。

### 10.2 Migration 旧库接管状态

- 只读 inspect 能盘点 schema 元数据并计算 fingerprint；ledger audit 能校验 manifest revision 连续性与 checksum。
- 这两项能力**仍不等于旧生产 schema baseline 已被验证**。ledger current 仅代表账本历史与当前 manifest 一致，不能证明物理 schema 与历史 migration SQL 完全一致。
- Issue #332 的受控 baseline adoption 尚未实现；生产旧库仍禁止直接执行 apply，禁止用包含 DROP 的 `sql/platform.sql` 覆盖。
- 后续新增真实 MySQL 测试正在验证“已有 ledger”的只读读取、valid-prefix 分类、checksum drift 分类，以及 inspect 不修改账本。该测试通过并合并前，不把此项视为完成。

### 10.3 仍然阻断生产上线

P0 凭据轮换/旧凭据撤销与历史处置（Issue #143）、main Ruleset 服务端强制保护（Issue #226）、生产 SSH 变更与备份恢复演练、旧库 baseline adoption、CPS 真实上下游财务对账、Scheduler fencing、Postback 历史数据审计、全站前端逐角色验收及生产部署健康检查仍未全部取得证据。

**结论：当前 main 的仓库 CI 已全绿，但生产上线尚未完成。**


## 11. 2026-12-03 当前发布证据更新（PR #335–#337）

### 11.1 当前 main 与合并后 CI

- 当前 main HEAD：`9af8ac0272a64129e968dec8c0e3db20ae0565b5`（PR #337 合并提交）。
- PR #335：新增真实 MySQL 8.0 已有账本只读审计测试，验证 valid manifest prefix、checksum drift 与账本数据不被 inspect 修改；已合并。
- PR #336：视图定义 SHA-256 摘要纳入 schema fingerprint；诊断结果只输出 endpoint host/port，不输出 DSN 认证信息；缺少 SHOW VIEW 可见性时标记视图定义不完整；已合并。
- PR #337：inspect 输出显式标记 `physical_schema_match_verified=false`、`baseline_adoption_eligible=false` 和实际 `fingerprint_scope`；已合并。
- PR #337 合并后 main push：Full Audit run `47049128192`、Emergency Security run `47049127852` 均已 completed/success；后端、前端浏览器 E2E、Python 兼容性与安全配置测试全部成功。

### 11.2 当前 migration inventory 的安全边界

- fingerprint 覆盖 tables、columns、indexes、constraints、checks、views；不覆盖 triggers、stored procedures、functions、events。
- 视图定义不可见时，`view_definitions_complete=false`，必须用具备 SHOW VIEW 权限的只读诊断账号复查。
- inspect 永远不会把物理 schema 等价标记为已验证，也不会授权 baseline adoption。
- Issue #332 的受控 baseline adoption 尚未实现。需要在生产等价副本上逐条比对旧库 schema 与 manifest 历史、形成经人工审批的 baseline 后，才能独立实现 adoption。旧生产库仍禁止直接执行 apply。

### 11.3 凭据轮换手册修订

PR #338 正在审查 SSH-only 生产凭据轮换手册，重点修正 systemd Environment 变量名枚举、不同服务 UID 的私钥文件权限方案及 GAM private_key_id 对照。该 PR 尚未合并；更重要的是，文档修订不等于生产凭据已轮换、旧 key 已撤销或 Git 历史已清理。

### 11.4 上线结论

**状态：main 代码持续修复且合并后 CI 全绿；生产上线仍未完成。** 尚缺生产凭据轮换/撤销与历史处置、main Ruleset 服务端强制保护、生产 SSH 迁移与备份恢复演练、旧库 baseline adoption、真实上下游财务对账、Scheduler fencing、全站逐角色验收及生产部署验证。


## 12. 2026-12-03 凭据手册与视图元数据补充

### 12.1 当前 main 基线

- 当前 main HEAD：`b95141962a3fea5f85cd1cd56d304cad6862c1a6`（PR #338 合并提交）。
- PR #340 已合并：视图完整性检查会比较 `information_schema.TABLES` 中 VIEW 数量与 `information_schema.VIEWS` 的摘要行数，缺少行或 NULL 定义均 fail closed。
- PR #338 已合并：SSH-only 凭据轮换手册修正 systemd 环境变量名枚举、不同服务 UID 的 owner-only 密钥副本和 GAM `private_key_id` 对照。
- PR #340 与 PR #338 的 PR-head Full Audit / Emergency Security 均通过。
- PR #338 合并后 main push：Full Audit run `47050677068` 的前端与 Python 兼容性作业已成功，后端全量测试仍在运行；Emergency Security run `47050677266` 的前端和后端安全测试均成功。必须以这两条 main push workflows 最终 completed/success 作为合并后 CI 证据。

### 12.2 当前旧库诊断边界

- inspect fingerprint 覆盖表、列、索引、约束、CHECK 和视图定义摘要；视图数量/定义摘要不完整时明确标记不完整。
- triggers、stored procedures、functions、events 仍不在指纹范围；inspect 返回 `physical_schema_match_verified=false` 与 `baseline_adoption_eligible=false`。
- Issue #332 的受控 baseline adoption 尚未实现。生产旧库仍禁止直接运行 migration apply，也禁止用 `sql/platform.sql` 覆盖旧库。

### 12.3 凭据处置边界

PR #338 只修订执行手册，不是生产凭据变更。JWT RSA/TLS/GAM 新凭据部署、消费者切换、旧凭据撤销、Git refs/forks/artifacts/caches/外部克隆清理与全量复扫，仍需由有权限的操作人通过生产 SSH / IAM 管理权限完成并留存非秘密审计证据。

### 12.4 发布结论

**仓库修复持续合并；生产上线仍未完成。** main Ruleset 强制保护、生产迁移与备份恢复演练、旧库 baseline adoption、真实上下游财务对账、Scheduler fencing、全站逐角色验收、凭据轮换/撤销及生产部署健康检查仍是上线门禁。


## 13. 2026-12-03 前端验收进展（PR #342、#344–#347）

### 13.1 当前 main

- 当前 main HEAD：`d2dbdf3380645260658bb87e9f9e3a48ea74fe87`（PR #347 合并提交）。
- PR #342：统一路由角色策略；Node 内置单测正式进入 Full Audit，避免依赖未安装的测试框架。
- PR #344：核心管理页面直接 URL / 首屏挂载 E2E 覆盖用户、产品、广告主、渠道、Offer、Cap、扣量管理。
- PR #345：扩展系统页面 E2E 覆盖任务调度、GAM Scheduler、审计日志、Telegram 通知、国家、监控、告警、趋势、性能优化；修复监控指标缺字段时页面崩溃。
- PR #346：验证 API 未启用客户不能进入 API 文档，API 已启用客户可以进入。
- PR #347：新增 47 个 /app 子路由的角色与验收矩阵，明确区分冒烟覆盖与完整页面验收待办。
- 上述 PR 的 PR-head Full Audit / Emergency Security 均通过；PR #345/#346/#347 的 Playwright E2E 与 Node 单测均通过。
- PR #347 合并后 main push：Full Audit run `47055837570`、Emergency Security run `47055837586` 当前仍在执行；须等全部 completed/success 后记录为 main CI 全绿。

### 13.2 当前前端覆盖边界

已覆盖部分路由守卫和约 16+ 个页面的直接 URL/首屏挂载冒烟；这不等于 47 个路由全部完成业务验收。剩余路由仍需按矩阵验证不同角色、API 返回结构、401/403/5xx、loading/error/empty、筛选分页导出、重复提交、破坏性操作确认、移动端布局和真实业务数据。

### 13.3 生产发布边界

仓库 CI 与页面冒烟通过不代表生产部署完成。旧库 baseline adoption、生产凭据轮换/撤销、main Ruleset 强制保护、备份恢复演练、CPS 真实上下游财务对账、Scheduler fencing、生产环境配置与健康检查仍未全部验收。


## 14. 2026-12-03 后续页面冒烟扩展（PR #349、#350）

- 当前 main HEAD：`bb9a1d5fb7d2a2155cf689d97f1c1e77bfb0364b`（PR #350 合并提交）。
- PR #349 新增 8 个广告数据路由冒烟：日报总览/国家/广告单元/明细、TB 搜索、后台广告数据行、广告数据健康、导入训练。
- PR #350 新增 9 个管理操作页冒烟：Postback IP 白名单、短链接、转化扣减、下游测试、点击日志、会话、缓存、斗篷、敏感路径探测。
- 两个 PR 的 PR-head Full Audit / Emergency Security 均通过；Playwright E2E 与后端测试均成功。
- 当前路由矩阵已将上述页面标记为浏览器冒烟已覆盖；这仍只代表直接 URL 与页面根组件挂载，不代表筛选、分页、导出、写操作、异常态及真实数据业务验收已完成。
- PR #350 合并后 main push Full Audit run `47057209120` 与 Emergency Security run `47057209159` 正在运行，最终结论待完成。

**生产上线状态未变：**生产 SSH 升级、旧库 baseline adoption、凭据实际轮换/撤销、main Ruleset、备份恢复、CPS 财务对账、Scheduler fencing 和生产健康检查仍未完成。

## 15. 2026-12-03 旧库 Schema Inventory 扩展（PR #358，已合并）

- PR #357 已合并：running / failed migration ledger 状态分别分类；未知状态按 invalid 阻断，避免旧库基线误放行。
- PR #358 已合并至 main，提交：`32ac2b0e5ecf1def9546b03b4ea24450bb6104a5`。
- PR #358 将触发器、存储过程/函数、事件的定义 SHA-256 摘要加入只读 inventory 指纹；不会把可执行 SQL 定义明文输出。
- 对可见对象存在 NULL 定义摘要时，结果明确标记扩展定义摘要不完整。
- MySQL information_schema 会按当前账号权限过滤对象；当前实现明确返回 `extended_object_visibility_verified=false`。即使查询成功，也不能证明不存在被权限隐藏的对象。
- `physical_schema_match_verified=false` 与 `baseline_adoption_eligible=false` 保持不变；此项改动不实现、不授权 baseline adoption。
- PR 增加 MySQL 8.0 隔离集成测试，创建临时 trigger / procedure / event 并验证对应元数据查询和定义摘要。
- PR #358 合并后 main push：Full Audit run `47078839112` 与 Emergency Security run `47078839084` 均已 completed/success；前端、后端、依赖漏洞审计、兼容性、安全配置和浏览器 E2E 均通过。

## 16. 2026-12-03 当前发布门禁复核

- 当前 main HEAD：`32ac2b0e5ecf1def9546b03b4ea24450bb6104a5`。
- 通过 GitHub branch API 读取到 `main.protected=false`、`protection.enabled=false`，必需状态检查 enforcement 为 off；PR #226 仍是发布治理阻断项。当前连接没有仓库管理权限，不能替仓库管理员启用规则。
- Issue #332 的受控 baseline adoption 尚未实现；旧生产库仍禁止直接执行 migration apply，也禁止运行包含 DROP 的 `sql/platform.sql`。
- Issue #143 的 JWT/TLS/GAM 凭据轮换、消费者切换、旧凭据撤销及 Git 历史清理尚无生产执行证据。
- Issue #266 的数据库权威租约、单调 fencing epoch 与逐业务副作用 fencing 尚未完成；当前超时锁 fail closed 是保守保护，不等于完整 fencing。
- Issue #268/#285 的 CPS 真实下游交付、受控补发、金额/数量/币种对账仍需生产验收；不能仅凭 mock API 或单测宣布财务闭环。
- Issue #272 的 47 个路由矩阵和页面首屏冒烟不等于所有角色、筛选分页、写操作、异常态及真实业务数据验收完成。
- 生产 SSH 部署、生产等价备份恢复演练、迁移锁/磁盘/耗时评估、systemd/Nginx/健康检查和回滚尚无可核验证据。

**结论：main 代码基线与合并后 CI 已通过；生产上线仍未获准。未完成上述门禁前不得将系统标记为已上线。**

## 17. 2026-12-03 后续核验补记（PR #360 与合并后 main CI）

- PR #360 已 squash 合并，合并提交：`6ea5543d72ab8babb7362797a396e8e55287da4f`。
- PR #360 对 MySQL `CURRENT_USER()` 账号标识仅保留用户名并隐藏 host 部分；缺失/异常标识按 unknown/redacted 处理。新增 IP、域名、缺少分隔符及空值单元测试。
- PR #360 的 PR-head Full Audit run `47080936077` 全部 6 项成功；Emergency Security run `47080936075` 两项成功。
- 合并后 main push：Full Audit run `47082153042` 与 Emergency Security run `47082153099` 均已 completed/success。Full Audit 的 backend、frontend、Python 3.10/3.11/3.13 Telegram 依赖兼容性、Python 3.13 密码哈希兼容性全部成功；Emergency Security 的后端安全配置测试和前端 lint/build 全部成功。
- 已按合并 SHA 查询 check-runs，所有检查均指向 `6ea5543d72ab8babb7362797a396e8e55287da4f`，并完成成功；当前 main HEAD 也核实为该 SHA。
- 再次读取 main Branch API：`protected=false`、`protection.enabled=false`、required status checks enforcement 为 `off`。Issue #226 仍需仓库管理员启用服务端 Ruleset，当前连接无管理权限。

### 17.1 本轮修复边界

本轮仅修复 Schema Inspector 诊断输出中的数据库账号 host 隐私暴露；没有执行生产数据库访问、迁移、凭据轮换或部署。Schema Inventory 的 metadata visibility 仍未被证明完整，`physical_schema_match_verified=false` 与 `baseline_adoption_eligible=false` 不变；Issue #332 受控 baseline adoption 仍未实现。

### 17.2 发布结论

**当前 main 代码与合并后 Full Audit / Emergency Security CI 已通过；生产上线仍未完成。** P0 凭据轮换/撤销与历史处置、main Ruleset、旧库 baseline adoption、生产备份恢复与迁移演练、CPS 真实下游财务对账、Scheduler fencing、全站前端逐角色验收及生产部署健康检查仍需取得可核验证据。


## 18. 2026-12-03 CPS 快照编码加固与合并后 CI（PR #363、#364）

### 18.1 当前 main 基线与 CI

- 当前 main HEAD：`e452a0025aa30d6d6bf732757459ae5d299c23d0`（PR #364 合并提交）。
- PR #363 已合并：CPS 快照加密密钥使用严格 URL-safe Base64 解码，拒绝非法字符；有效 32 字节密钥格式保持兼容。
- PR #364 已合并：CPS 加密快照密文解密同样使用严格 URL-safe Base64 校验，并增加尾随非法字符/畸形后缀回归测试；AES-GCM、AAD 与投递语义未放宽。
- PR #363 合并后 main push：Full Audit run `47086230969` 的 6 项任务全部 completed/success；Emergency Security run `47086230975` 的 2 项任务全部 completed/success。
- PR #364 合并后 main push：Full Audit run `47087227761` 的 backend、frontend、Python 3.10/3.11/3.13 Telegram 依赖兼容性及 Python 3.13 密码哈希兼容性共 6 项全部 completed/success；Emergency Security run `47087227763` 的后端安全配置与前端 lint/build 共 2 项全部 completed/success。

### 18.2 前端路由文档一致性

- 复核发现路由矩阵顶部已将顶层 404 标为浏览器冒烟已覆盖，但文末历史补记仍写“顶层 404 路由仍待覆盖”，形成文档内部矛盾。
- 本轮同步修正文案：PR #362 已覆盖未知路径 404 标题、Dashboard 返回链接及点击后的真实路由跳转。
- 该项仅修正文档状态一致性；47 个子路由的页面首屏冒烟仍不等于完整业务验收，真实 API、异常态、筛选分页、写操作、角色边界和生产数据验收仍需按矩阵继续完成。

### 18.3 未解除的生产上线阻断

- Issue #143：JWT/TLS/GAM 新凭据部署、全消费者切换、旧凭据撤销及完整 Git 历史/refs/artifacts 清理仍无生产执行证据。
- Issue #226：main Branch API 仍返回 `protected=false`，必需状态检查 enforcement 为 off；须由仓库管理员启用 Ruleset 并复核。
- Issue #332：只读 Schema Inventory 已扩展，但受控 baseline adoption 尚未实现；旧生产库仍禁止直接执行 migration apply，禁止用 `sql/platform.sql` 覆盖。
- Issues #268/#285：CPS 代码层加密快照与受控补发保护增强，不代表真实下游投递、双人核验、金额/数量/币种逐笔对账或生产放量已验收；Retry Outbox Worker 必须继续默认关闭。
- Issue #266：通用 Scheduler 的完整 DB 权威 fencing epoch 与每个业务副作用边界仍未完成。
- Issue #272：路由冒烟覆盖不等于全站逐角色、真实 API 和交互验收完成。
- 生产 SSH、迁移副本演练、数据库/Redis 备份恢复、systemd/Nginx 健康检查、监控告警、回滚和业务冒烟仍未取得可核验证据。

### 18.4 发布结论

**当前 main 的 PR #363/#364 合并后 Full Audit 与 Emergency Security 均已全绿；生产上线仍未完成。** 本节的 CI 证据只覆盖隔离 CI 环境。不得据此开启 CPS Worker、执行旧生产库迁移、宣称凭据已轮换，或将系统标记为已上线。


## 19. 2026-12-03 CPS Outbox 恢复边界与最新 main CI（PR #365、#366）

### 19.1 当前 main 与合并后 CI

- 当前 main HEAD：`9007b13a106684978fa852d2d00053cbbb618009`（PR #366 合并提交）。
- PR #365 已合并：修正前端路由矩阵中顶层 404 冒烟覆盖状态的历史文案冲突，并记录此前 CPS 快照严格编码加固的发布证据。
- PR #365 合并后 main push：Full Audit run `47088202223` 的 backend、frontend、Python 兼容性共 6 项全部 completed/success；Emergency Security run `47088202145` 的 2 项全部 completed/success。
- PR #366 已合并：补齐 CPS Retry Outbox 过期处理中记录的恢复候选条件，将缺失 `heartbeat_at` 的异常租约纳入 fail-closed 恢复；新增 MySQL 8.0 / REPEATABLE READ 回归测试，异常记录停车为 `unknown`，保留 dispatch_count，不自动重发。
- PR #366 合并后 main push：Full Audit run `47089378276` 的 backend、frontend、Python 兼容性共 6 项全部 completed/success；Emergency Security run `47089378269` 的 2 项全部 completed/success。

### 19.2 CPS 恢复修复的安全边界

- 新增条件用于识别心跳缺失的异常 processing 租约；恢复逻辑仍不会发起 HTTP 请求，也不会把记录重新放回 pending。
- 若原决策已持久化 sent，仅修复 Outbox/Attempt 状态；否则转为 unknown 并等待人工核对。
- 该修复不构成 CPS 真实下游交付验收，不改变 Retry Outbox Worker 默认关闭的生产策略。真实下游响应、超时/断连、财务金额/数量/币种对账、备份恢复与生产灰度仍需独立验证。

### 19.3 当前发布门禁

- 当前 main Branch API 仍返回 `protected=false`、`protection.enabled=false`、required status checks enforcement 为 off；当前 GitHub 连接无仓库管理权限，须由仓库管理员配置并复核 Ruleset。
- Issue #332 的旧生产库受控 baseline adoption 尚未实现；只读 inventory 的元数据可见性仍未被证明完整，旧库不得直接执行 migration apply。
- Issue #143 的 JWT/TLS/GAM 凭据实际轮换、所有消费者切换、旧凭据撤销和 Git 历史清理仍无生产证据。
- Issue #266 的通用 Scheduler 完整 fencing 与逐业务副作用保护仍未完成。
- Issue #272 的全站页面逐角色、真实 API、异常态、筛选分页和写操作验收仍未完成。
- 生产 SSH 部署、生产等价备份恢复演练、迁移/回滚、systemd/Nginx/监控健康检查及业务冒烟仍未取得可核验证据。

**结论：PR #365/#366 已合并，合并后 main Full Audit 与 Emergency Security 均全绿；生产上线仍未完成，所有未取得生产证据的门禁继续保持阻断。**
