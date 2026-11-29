# Platform 发布门禁状态（2026-11-29）

> 本文件记录当前 main 的可核验状态。它是发布门禁快照，不代表已经部署生产。
> 审计范围：GitHub 仓库当前树、GitHub Actions 合并后运行结果和现有发布文档。
> 本轮未连接生产服务器、生产 MySQL、Redis、云 IAM 或第三方广告接口。

## 1. 当前代码与 CI

- 当前 main HEAD：`820adf9d18a8a16d04b1bc80736c20ffa8716a54`。
- PR #205 已合并：https://github.com/Helong0511/Platform/pull/205
- 合并后 Full Audit CI：Run `46236232461`，结论 `success`：
  https://github.com/Helong0511/Platform/actions/runs/46236232461
- 合并后 Emergency Security CI：Run `46236232494`，结论 `success`：
  https://github.com/Helong0511/Platform/actions/runs/46236232494
- Full Audit 覆盖后端依赖漏洞审计、Python 编译、单元测试、前端依赖安装、lint、build、Playwright Mock API E2E，以及指定 Python 版本兼容性任务；本次所有 jobs 均成功。
- 前端本次 CI 日志明确报告：全部依赖漏洞数为 0，生产依赖漏洞数为 0（npm audit all / production）。
- CI 仅证明指定 SHA 在隔离 GitHub Actions 环境通过，不证明生产配置、真实第三方凭据、真实数据迁移或服务器运行状态。

## 2. 当前仍被 Git 跟踪的敏感材料（上线阻断）

通过 main 的 Git tree 核对，以下路径仍被跟踪：

- `keys/private_key.pem`
- `nginx/btfrx.online/client.btfrx.online.key`
- `secrets/gam-23347342743.json`
- `secrets/gam-23348711678.json`

仓库当前为公开仓库。凭据暴露处置文档已将这些材料列为应按可能泄露处理的私钥/服务账号密钥。此处仅列路径，不复制或展示任何凭据内容。

**禁止只删除文件而不先轮换凭据。** 正确顺序：

1. 由凭据所有者通过对应官方控制台吊销/轮换 GAM 服务账号密钥、JWT RSA 密钥对，以及仍在用或无法证明已废弃的 TLS 私钥/证书。
2. 将新凭据迁移到仓库外的受控目录或密钥管理设施，核验运行账号权限和真实服务读取路径。
3. 验证 JWT 新公私钥匹配、登录/刷新兼容；验证 GAM 报表任务读取新凭据；核对线上 TLS 证书公钥指纹并验证证书链。
4. 完成上述验证后，才从 Git index 移除仓库内敏感文件，并安排 Git 历史重写、所有 refs/标签扫描、协作者和部署克隆同步。
5. 轮换/吊销、运行时迁移和历史清理均须保存外部审计证据；历史重写不能撤销已被第三方保存的副本。

截至本快照，没有凭据所有者提供轮换完成证据；本轮没有执行吊销、密钥生成、生产迁移或历史重写。

## 3. 发布基础设施与数据门禁

以下事项尚未获得生产验收证据：

- 仓库当前仅核实到 `.github/workflows/ci.yml` 和 `.github/workflows/ci-full-audit.yml`；没有确认到可执行生产发布的 GitHub Actions 部署工作流。
- 未连接目标 Ubuntu 主机；systemd 服务、Nginx、目录属主/ACL、环境变量、进程健康和回滚流程均未在目标机验证。
- 未连接生产 MySQL/Redis；数据库备份恢复、代表性旧 schema 全量迁移、中断续跑、锁等待/耗时、应用兼容回滚均未完成生产等价演练。
- 未验证 Redis 生产版本、持久化、内存上限/淘汰策略、故障恢复和告警。
- 未执行第三方 Postback/Outbox 的真实端到端生产冒烟；CI Mock API 与隔离 MySQL/Redis 测试不能替代真实外部平台验证。
- main 分支保护状态尚未得到可验证的启用证据；需在 GitHub 仓库设置中要求 PR、必需检查、禁止 force push 和删除分支，再核验生效。

## 4. 发布结论

当前结论：**代码合并和 CI 验证通过；生产上线仍被凭据暴露处置、生产主机/数据库/Redis 验收和发布流程缺失阻断。**

不得将“main CI 全绿”表述为“生产已上线”或“可直接上线”。不得在未轮换旧凭据前删除密钥文件，不得在未备份和审批前执行生产 migration。

## 5. 下一步执行顺序

1. 凭据所有者完成密钥轮换/吊销，并通过安全渠道提供“已完成”的验证结果（不要在聊天或 GitHub issue/PR 中粘贴任何密钥）。
2. 获得目标主机的安全运维访问方式，先只读核验 OS、服务、配置路径、MySQL/Redis 版本和备份状态。
3. 在生产等价隔离副本完成迁移、数据核对、恢复与回滚演练。
4. 清理当前树敏感文件并重写 Git 历史，随后执行全 refs 秘密扫描。
5. 补齐部署工作流/手工发布脚本、分支保护和上线后健康检查；对最新 main SHA 再跑完整 CI。
6. 经维护窗口审批后按 runbook 发布，执行内部转化/扣量/币种/第三方上报冒烟，观察指标后再开放流量。

