# CPS 中转管理实施说明

## 本次实现范围
- 上游沿用现有 \`Advertiser\`，下游沿用现有 \`Publisher\`。
- 独立 CPS 配对配置表以 \`(advertiser_id, publisher_id)\` 为唯一键，允许完整多对多绑定。
- 独立决策表按事件和 Publisher 分别保存，幂等键与唯一事件键均包含目标 Publisher。
- 新增管理员配置 API 与独立菜单页面。
- 不修改 \`postback_conversions.payout\` 或 \`original_payout\`，不复用 CPL 扣减规则。

## 重要上线限制
当前阶段完成的是 CPS 配置管理与决策持久化结构。尚未将决策接入 Postback 首次入队、转发 URL/POST 参数、失败重试队列重建、统计和明细查询。生产环境不得执行迁移后启用 CPS 扣减，必须等待转发链路接入及集成测试通过。

## 数据库迁移
执行前备份数据库并确认 \`advertisers\`、\`publishers\` 均为 InnoDB。迁移文件为 \`sql/migrations/20261201_cps_many_to_many_bindings.sql\`。迁移仅创建新表，不修改既有财务记录。回滚前先导出 CPS 配置和决策审计数据，再按依赖顺序删除决策表和配置表。

## 业务约束
- 无 CPS 配置时保持现有转发行为。
- 配置读取或决策写入发生数据库错误时必须 fail-closed，不得绕过扣减。
- 决策一经落库即冻结规则快照；配置变更不得重算历史事件。
- 同一事件的不同 Publisher 独立决策、独立入队、独立重试。
- 金额使用 Decimal/DECIMAL；统计必须按币种分组，禁止跨币种合计。
