# CPS 海外运营商计费与订阅通知接入设计

> 状态：设计评审稿；本文件不代表已实现、已迁移或已通过真实运营商联调。
>
> 依据：用户提供的 `data_sync_tables_mysql8.sql`（海外数据同步协议 201809，覆盖 TH/MY/GH/KE）以及当前 Platform CPS / Postback 源码。协议未提供的认证、事件唯一性、状态码和时区语义均标记为待合作方确认，不在实现中猜测。

## 1. 结论与集成边界

上传 SQL 的三个实体有业务价值，但原样 DDL 不能直接用于生产：

- `operator_config`：运营商及 SP 通道目录，适合作为运营商维度主数据。
- `billing_notify_log`：一次计费通知的追加式事件历史。
- `subscribe_notify_log`：REGISTER / UNREGISTER 订阅生命周期事件历史。

它们属于 CPS 的海外接入域，不取代现有核心：

- Advertiser 仍代表 CPS 上游业务主体。
- Publisher 仍代表 CPS 下游接收主体。
- `cps_binding_configs` 仍负责 Advertiser—Publisher 多对多绑定和每个配对独立扣量规则。
- `cps_forward_decisions` 仍负责每个事件、每个下游的不可变扣量决策和币种/金额快照。
- `postback_forward_queue` 与现有受控重试设施继续负责下游投递。

不建立第二套 CPS 扣量算法、第二套 Publisher 转发器或绕过既有决策审计的“快捷转发”路径。

## 2. 当前代码衔接审查

当前 CPS 入队服务 `enqueue_cps_forward_targets` 接收 `PostbackConversion` 与点击归因上下文，并从转化记录或归因上下文解析 Advertiser。它按 Advertiser 读取全部有效绑定，对每个 Publisher 单独创建决策及转发队列。

现有通用 Postback 入口为 `/postback/{platform}`，其处理流水线依赖平台 Handler 标准化数据、Click 归因和既有转化身份。海外运营商协议则是独立的 HTTP GET 通知，提供 `linkid/mobile/cmd/spnumber/status/price/operator/paramOne/paramTwo`，不保证提供 Click ID 或现有平台所需字段。

因此不能只把参数改名后调用通用 Postback 入口。必须增加独立的海外接入适配层，并让其显式映射到已验证的 Advertiser 和 CPS 事件身份，再调用共享的 CPS 决策/扇出服务。建议先将 CPS 决策服务的输入从“必须依赖点击归因的 PostbackConversion”抽象为明确的标准事件对象；现有 Postback 流程适配该对象，海外通知适配器也适配该对象。此项重构必须保持现有 Postback 行为兼容，并通过回归测试。

## 3. 上传 SQL 的具体问题

### 3.1 运营商配置

原表唯一键 `(country_code, operator_code, spnumber)` 可作为运营商/通道自然键候选，但不能代表上游账号身份。一个运营商、SP 通道可对应多个合作账号、产品和结算关系。

建议：
- 主键继续使用代理生成的 BIGINT UNSIGNED 或与项目现有 ID 类型统一；外部协议代码不作主键。
- `country_code` 统一规范为 ISO 3166-1 alpha-2 大写值；国家名称仅作展示快照，避免以名称关联。
- 运营商代码在国家范围内唯一，运营商与 SP 通道拆分为主数据及通道关系，避免把通道号码当成运营商本身。
- 增加启停状态、有效期和审计字段。
- 增加独立上游来源配置，关联 Advertiser、运营商、SP 通道、协议版本和认证凭据引用。凭据只保存 Secret Manager / systemd credential 的引用，不存明文。

### 3.2 计费通知

原表 `UNIQUE(linkid)` 未证明安全。协议说明仅称移动侧唯一 ID，没有承诺跨国家、运营商、SP、账号、事件类型全局唯一。

事件唯一键必须以合作方协议确认的范围为准。候选范围是：
`upstream_source_id + event_type + linkid`；
如果同一来源的 linkid 仍可复用，还需纳入协议明确规定的业务周期/产品标识。不得未经协议确认就把 mobile 或 price 加进幂等键。

`price` 是当地货币金额，但原表没有 currency。不能根据 IP、手机号、国家显示名或运营商字符串推断币种。每笔金额必须有：
- `currency`：ISO 4217 三字母代码。
- `currency_source`：例如 partner_contract、operator_config、explicit_payload、system_fallback_usd、legacy_unknown。
- 若来源无法确认，保留 USD 兜底来源标签只适用于系统兼容要求；对海外真实计费事件应默认隔离/待核实，不能把未知币种金额当 USD 参与结算或跨币种汇总。

金额转换使用 Decimal，不使用 float。保存上游原始金额字符串（受长度限制）和解析后的 DECIMAL；解析失败时拒绝进入财务计算，但可以保留脱敏后的拒绝审计。

### 3.3 订阅通知

`REGISTER` / `UNREGISTER` 是生命周期事件，不是计费事件。两类事件必须拥有独立的事件类型命名空间，不能因为 linkid 相同就相互去重。

保留追加式订阅事件历史，并通过事务性事件处理更新当前订阅投影。当前状态至少需要区分 active、unsubscribed、unknown / pending_review；处理乱序时使用经协议确认的事件时间/版本，而不能只用服务器到达顺序覆盖。

`param_one` / `param_two` 在协议中原始类型为 String。原表直接定义 DATETIME 会丢失格式证据。建议保存有界原始时间字符串、解析后的 UTC 时间、解析状态和时区/偏移依据。未提供时区的本地时间不能静默解释为服务器时区。

### 3.4 PII 与原始参数

原表 `mobile` 和 `raw_params` 明文存储不满足最小化原则。GET URL 可能进入代理访问日志、应用日志、APM 和浏览器历史；不能以“数据库脱敏”作为唯一保护。

必须：
- 在 Nginx/应用层禁止记录完整查询字符串或对敏感参数做可靠脱敏。
- 原始请求只允许短期、加密、严格授权的取证存储；普通事件表只存脱敏字段和受控引用。
- 手机号如业务确需回查，使用加密列；精确匹配使用带密钥 HMAC 索引，不使用普通 SHA256 以免低熵枚举。
- 配置数据访问权限、审计和明确保留期限/清理任务。
- 不将手机号、原始 GET 参数、签名、Token 写入普通日志、下游 URL 或 CPS 规则快照。

## 4. 建议逻辑数据模型

建议按职责拆分，不要求一次性创建所有表：

1. `cps_operator_catalog`：国家、运营商主数据。
2. `cps_operator_channels`：运营商 SP 通道及其有效期。
3. `cps_upstream_sources`：上游接入身份；关联 Advertiser、通道、协议版本、认证策略、币种规则和启停状态。
4. `cps_billing_notify_events`：计费事件历史；包含 source、外部事件 ID、状态原值/标准值、金额、币种来源、业务时间、到达时间、PII 加密引用、payload 摘要和处理状态。
5. `cps_subscription_notify_events`：REGISTER/UNREGISTER 事件历史；独立幂等键和事件状态。
6. `cps_subscription_current_state`：订阅当前投影；通过事务性消费者更新。
7. `cps_inbound_event_outbox`：接入事务提交后可靠触发 CPS 决策，防止“通知已保存但未扇出”。
8. 复用 `cps_binding_configs`、`cps_forward_decisions`、`postback_forward_queue` 和既有受控重试 Outbox，不复制它们。

表名前缀应与项目既有命名规范及最终评审保持一致；上述为逻辑名称，不是已批准 migration 名称。

## 5. 接入与处理事务

建议处理顺序：

1. 根据独立的 source key 解析上游来源，校验来源启用状态。
2. 校验请求方法、参数大小、字段类型、来源 IP；认证方式必须来自已确认的合作方协议，IP 白名单不能替代签名认证。
3. 规范化国家、运营商、SP 通道、状态、金额、币种及业务时间。
4. 使用来源作用域的幂等身份写入接收收据。
5. 在同一数据库事务中写入事件历史和 dispatch outbox；重复事件返回协议约定的成功应答但不重复产生业务副作用。
6. Outbox Worker 锁定事件并创建标准 CPS 事件；以 source 映射的 Advertiser 为上游。
7. 复用 CPS M:N 绑定决策，对每个 Publisher 独立应用数量扣量和金额扣量。
8. 保存每个下游不可变决策、币种来源、金额快照和目标快照，再入现有转发队列。
9. 下游投递遵循当前 CPS unknown 停车和人工核对策略；不得把超时简单视为失败后无限自动重发。
10. 订阅事件更新订阅投影，并与计费事件分开统计、对账。

事件历史、收据和 Outbox 的写入应处于同一事务；跨系统 HTTP 请求不得放在数据库事务中执行。

## 6. 必须由协议/业务方确认的事项

在下列问题明确之前，不得启用真实运营商写入或真实下游投递：

- 每个国家、运营商、SP 通道的正式代码和归属关系。
- 上游 Advertiser 与运营商账号、产品、SP 通道的映射。
- linkid 的唯一性范围、复用周期，以及 REGISTER/BILLING/UNREGISTER 是否共享 ID。
- 计费 status 的完整枚举、大小写、成功/失败/冲正/退款语义。
- price 的币种、精度、正负号、是否含税、是否为扣款金额或结算金额。
- paramOne/paramTwo 的准确含义、格式、时区、是否可为空及 AIS/DTAC ref 的外部获取流程。
- 签名/认证算法、密钥轮换、重放窗口、来源 IP 段及合作方重试策略。
- 成功响应的 HTTP 状态码、响应体、字符集、超时和重复通知应答约定。
- 订阅状态乱序时的权威版本/事件时间，以及退订是否可撤销。
- PII 合法处理依据、保留期限、访问主体及跨境数据要求。
- 各下游是否允许接收计费/订阅事件，以及各自字段映射和币种约定。

## 7. 实施阶段与验收门槛

### 阶段 A：纯设计和代码契约
- 完成逻辑模型、事件身份、状态映射、币种来源和 PII 数据流评审。
- 抽象共享 CPS 标准事件输入，不改变现有 Postback 的结果。
- 建立状态映射和时间/金额解析的纯函数测试。

### 阶段 B：数据库和接入安全
- 新增可重复执行的版本化 migration，纳入 manifest 与 SHA-256。
- 为 source/event identity 建唯一约束，验证 MySQL NULL/排序规则语义。
- 进行并发重复请求、事务回滚、Outbox 崩溃恢复、PII 清理测试。
- 在测试库演练 DDL、备份恢复、回滚/forward-fix。

### 阶段 C：接入、CPS 扇出和订阅投影
- 实现独立接收 API、认证、来源映射、幂等、事务 Outbox。
- 计费事件调用共享 CPS 决策服务；订阅事件仅更新订阅投影，除非业务明确要求向 Publisher 分发。
- 实现限流、批处理、死信/人工核对、保留策略和告警。

### 阶段 D：验证
- 四国、各运营商、成功/失败/未知状态、金额缺失/非法/不同币种、时间格式异常。
- 同一事件并发重复、不同 source 相同 linkid、不同 event type 相同 linkid。
- 上游重复推送、乱序 REGISTER/UNREGISTER、Outbox worker 重启。
- 多上游→单下游、单上游→多下游、多对多配对独立扣量。
- 验证既有普通 Postback、CPL 扣减、Cap、审批和转发路径无回归。
- 真实联调先使用隔离测试来源与测试下游，禁止触达正式合作方或生产数据。

### 阶段 E：发布
- 测试服务器身份、域名、数据库隔离、资源容量和备份恢复全部确认。
- 全量 CI、前后端交互 E2E、迁移等价副本演练通过。
- 配置真实合作方认证前完成凭据注入、轮换和访问控制。
- 先灰度单一测试来源，再按业务审批扩大；提供暂停开关和可观测回滚方案。

## 8. 当前未完成项（不得误报为已上线）

- 海外协议认证和状态语义尚未取得正式确认。
- 尚未实现上述海外接入 API、模型、migration、Worker 和订阅投影。
- 尚未在测试服务器运行 migration 或真实端到端测试。
- 尚未验证运营商回调与下游真实响应。
- 不能仅凭现有 CPS CI 通过判定海外接入模块生产就绪。
