# CPS 上游入站 IP 白名单

## 规则

- 白名单按广告主（上游）独立保存，不与其他上游共享。
- 多个地址使用英文逗号分隔，例如 `203.0.113.10,198.51.100.0/24,2001:db8::/32`。
- 支持 IPv4、IPv6 精确地址及 CIDR 网段；配置保存前完整校验，任何非法项都会拒绝整次保存。
- 空白名单表示不允许任何 CPS 入站来源（fail-closed），不会继承全局 Postback 白名单。
- CPS 来源 IP 由既有 `get_client_ip` 逻辑解析。只有连接来自配置的可信代理时，才接受其 Cloudflare / X-Forwarded-For / X-Real-IP 转发信息；不可信来源提交的转发头不参与判定。
- 通过 Click/签名追踪令牌的可信归因确定 advertiser，再检查该 advertiser 是否有 CPS 绑定并执行专属白名单。
- 非 CPS 的普通 Postback 继续使用原有全局白名单及待审批逻辑。

## 拒绝行为与审计

CPS 上游来源不在其白名单内、来源 IP 缺失或格式无法解析时：
1. 写入 `cps_inbound_ip_denied_logs`，记录 advertiser ID、platform、来源 IP、拒绝原因及时间。
2. 不保存通知 payload、点击参数、认证凭据或其他回调原文。
3. 返回 HTTP 403；不进入通用 Postback 待审批队列，不创建正式转化，不执行扣量/Cap，不创建 CPS 决策或下游发送任务。

管理员可在广告主管理页面查看每个上游最近 100 条拒绝记录。CPS API 也提供分页拒绝记录查询接口。

## 数据库迁移

在部署代码前，先备份数据库并执行：

```sql
SOURCE sql/migrations/20261203_cps_advertiser_inbound_ip_allowlist.sql;
```

迁移增加 `advertisers.cps_inbound_ip_whitelist` 和 `cps_inbound_ip_denied_logs`。

## 生产启用顺序

**注意：已有 CPS 广告主迁移后白名单默认为空，CPS 入站通知会被拒绝。**

1. 备份数据库并验证可恢复。
2. 在维护窗口执行迁移。
3. 在广告主管理页面为每个实际发送 CPS 通知的上游填写并核对 IP/CIDR；不要把所有上游配置成共享大网段。
4. 核实服务器可信代理配置及真实来源 IP，确认任意客户端伪造的转发头不会被采信。
5. 先用一个测试上游分别验证允许 IP（成功）和非允许 IP（403 且产生审计记录）。
6. 检查拒绝请求不会进入 pending、conversion、deduction、Cap、CPS decision、forward queue。
7. 逐个上游启用流量并监控拒绝记录。

本功能尚未执行生产迁移或真实下游发送；生产环境必须完成上述逐项验收后再放量。
