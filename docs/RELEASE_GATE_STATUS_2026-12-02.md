# Platform 发布门禁状态（2026-12-02）

> 本文件是发布门禁快照，不代表生产已部署。所有状态均以对应 SHA、CI 运行、GitHub Issue 和生产负责人提供的外部证据为准。
> 本轮只访问 GitHub 仓库与 Actions；未连接生产 SSH、MySQL、Redis、GCP IAM 或真实下游广告平台。

## 1. 代码合并与 CI

本快照生成时 main HEAD：`3c17bddfb3825dae9c15310b2832a89bbecafce6`。

近期已合并并完成 PR head CI 的改动：

| PR | 合并提交 | 内容 |
|---|---|---|
| #306 | `24a13a82a26091a343e6a1f00ec1578264f65673` | CPS 下游认证凭据版本化与安全注入 |
| #307 | `f31b18f13d28bcb34fc68f9b7eead85da183761b` | CPS 补发配置版本解析 fail-closed |
| #309 | `aceff99373f6b2c03d3ab74fe38523aef8ebfdb3` | 独立 CPS Retry Outbox Worker 与双人审批链路 |
| #310 | `0d1ab5706b7e938d9887e846478b920add345d03` | CPS Retry Outbox fencing lease |
| #312 | `913d7c89034d6eecefad6dc99dab576293105862` | CPS 页面分页竞态、受控补发申请/审批/审计界面与 E2E |
| #316 | `b1687c125389d59989dc2f3612e5d43549ff2574` | CPS 冻结目标快照 SHA-256 指纹严格校验 |
| #317 | `78e30b53574629737c1500864420b749eadd7323` | 第三方上报列表/统计请求竞态与浏览器回归 |
| #318 | `3c17bddfb3825dae9c15310b2832a89bbecafce6` | CPS Advertiser/Publisher ID 严格解析，拒绝 bool/float/非法输入 |

PR #318 的 Full Audit CI 与 Emergency Security CI 在 head `82da8bddd2fa658f6fc561d8d085045cf4ade143` 均为 success。PR #317、#316、#312 的相应 head CI 也均成功。

本快照生成时，PR #318 合并后的 main SHA `3c17bddfb3825dae9c15310b2832a89bbecafce6` 的 Full Audit 与 Emergency Security CI 正在运行；必须等待这两个工作流在该 main SHA 上 completed/success 后，才可记录合并后 CI 全绿。

CI 只证明指定 SHA 在隔离 GitHub Actions 环境通过，不代表真实生产配置、迁移、凭据、数据或第三方回调已经验收。

## 2. P0 安全阻断：历史凭据暴露

关联 Issue：[#143](https://github.com/Helong0511/Platform/issues/143)，保持 Open。

对当前 main Git tree 的路径扫描未发现以下已移除文件：
- `keys/private_key.pem`
- `nginx/btfrx.online/client.btfrx.online.key`
- `secrets/gam-23347342743.json`
- `secrets/gam-23348711678.json`

当前树路径扫描只命中模板文件 `.env.example`。这不等于凭据泄露处置完成：
- 没有证明 JWT RSA 私钥已轮换、所有 API/Scheduler 已切换且旧 Token 失效策略通过验收；
- 没有证明线上 TLS 私钥/证书已核对、轮换、reload 和外部握手验证；
- 没有证明 GAM 服务账号新凭据已部署、真实报表访问成功、旧 key 已吊销；
- 没有扫描/清理完整 Git 历史、tags、forks、CI artifacts、缓存和外部克隆；
- 没有取得凭据所有者提供的轮换/吊销审计证据。

安全顺序必须是：确认用途和依赖 → 部署新凭据 → 验证所有生产服务 → 吊销旧凭据 → 清理历史 refs/artifacts → 全量复扫。禁止在新凭据部署验证前重写历史或只删文件冒充泄露处置完成。

## 3. CPS 财务闭环仍待生产验收

关联 Issue：[#268](https://github.com/Helong0511/Platform/issues/268)、[#285](https://github.com/Helong0511/Platform/issues/285)，保持 Open。

已合并的代码包括 M:N Advertiser-Publisher 绑定、不可变决策快照、双人审批、独立 Retry Outbox、fencing lease、凭据引用/版本及管理页面。但以下项目仍未取得生产验收证据：
- 真实 MySQL 多 Worker 并发 claim、租约到期、旧 Worker 迟到、崩溃与网络超时故障注入；
- 真实 Publisher URL/参数模板/归因来源/认证轮换后的漂移检测；
- 真实下游逐笔对账与金额/币种核对；
- 生产数据库迁移、备份恢复、回滚和受控放量；
- CPS Retry Worker 生产开关仍默认关闭；不得将审批通过描述为已经发出下游请求。

unknown 投递状态必须停车。没有可证明的“未送达”证据时，不允许自动重发；不得把 CPS 补发 Outbox 转入普通 Postback 队列。

## 4. 其他上线阻断

- [#226](https://github.com/Helong0511/Platform)：main 分支保护与必需 CI 检查。当前连接读取 Branch Protection API 返回 403 Resource not accessible by integration，不能据此验证规则是否已启用；需要仓库管理员在 Settings/Rulesets 中配置并由有权限的身份复核。
- [#266](https://github.com/Helong0511/Platform/issues/266)：通用 Scheduler 分布式执行租约、心跳和业务副作用 fencing 未完成。CPS 专用 fencing 不代表通用 Scheduler fencing 已完成。
- [#272](https://github.com/Helong0511/Platform/issues/272)：全站视图逐页审计仍在继续；目前只覆盖部分关键 CPS 与第三方上报页面，不能声称所有页面完成浏览器验收。
- [#146](https://github.com/Helong0511/Platform/issues/146)：Postback event_name 历史 NULL/空白数据审计、冲突裁决、回填和 NOT NULL schema 收敛待生产只读数据核验。
- 仓库当前仅发现 CI 工作流 `.github/workflows/ci.yml` 与 `.github/workflows/ci-full-audit.yml`，没有可确认的生产部署工作流；未验证 systemd、Nginx、生产环境变量、MySQL/Redis、告警和回滚。

## 5. 生产发布前必须取得的证据

1. 凭据所有者完成 JWT/TLS/GAM 轮换、运行时切换和旧凭据吊销；不得把任何秘密贴到 Issue、PR 或聊天。
2. 仓库管理员配置并验证 main 保护规则：PR 合并、Full Audit 与 Emergency Security 必需检查、禁止 force push 和删除 main。
3. 在目标 Ubuntu 主机只读核验服务账号、systemd、Nginx、配置路径、环境变量名称、MySQL/Redis 版本与备份状态。
4. 在生产等价隔离副本完成所有待发布 migration 的旧 schema 升级、重跑、中断恢复、回滚兼容和数据对账演练。
5. 验证数据库与 Redis 备份可恢复；确认发布/回滚负责人、维护窗口、告警接收人。
6. 取得真实上下游接口测试账号与书面授权后，执行受控 Postback/CPS 端到端冒烟、逐笔金额/币种核对。
7. 对最终发布 SHA 重新执行 Full Audit 与 Emergency Security；部署后执行健康检查、关键业务冒烟和观察窗口，满足条件后才逐步开放流量。

## 6. 发布结论

**当前状态：代码持续修复并合并 main；CI 以每个具体 SHA 为准；生产上线尚未完成。**

在 P0 凭据轮换/吊销与历史清理、生产基础设施验收、迁移/备份恢复演练、真实下游对账和受控发布全部有可核验结果前，不得宣称系统已经上线或财务闭环已经完成。
