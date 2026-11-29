# 发布审计证据更正（2026-11-29）

本文对较早发布手册中仍保留的历史审计结论作时间边界澄清。它不代表生产环境已验收或已部署。

## 1. 前端依赖审计：历史 2 项 High 已被当前 CI 结果取代

旧文档 `docs/DEPLOYMENT_READINESS_RUNBOOK_2026-11.md` 第 7、8 节及后续历史记录仍保留“npm audit 存在 2 项 production High”的历史说明。该说明对应较早依赖锁文件，不应继续作为当前依赖状态。

当前 main 的合并后 Full Audit：
- Run：`46236232461`
- SHA：`820adf9d18a8a16d04b1bc80736c20ffa8716a54`
- `npm audit`：全部依赖 0 vulnerabilities
- `npm audit --omit=dev`：生产依赖 0 vulnerabilities
- `follow-redirects` 在当前 lockfile 固定为 `1.16.3`

证据链接：
- https://github.com/Helong0511/Platform/actions/runs/46236232461
- https://github.com/Helong0511/Platform/blob/main/frontend/package-lock.json

注意：零漏洞结论仅适用于上述 SHA 的 CI 扫描快照。每次依赖变更或新提交后必须重新扫描；这不能替代服务器运行环境、Python 依赖、镜像/系统包或运行时配置审计。

## 2. 当前 main CI 证据

PR #205 合并后的 main SHA `820adf9d18a8a16d04b1bc80736c20ffa8716a54`：
- Full Audit CI Run `46236232461`：success
- Emergency Security CI Run `46236232494`：success

本次发布门禁文档 PR #217 合并后的 main SHA `e3d26a3f71b27def4ab5d8a902c93cb0c4dd3157` 已触发新的完整流水线：
- Full Audit CI Run `46238820011`
- Emergency Security CI Run `46238820046`

上述两项新流水线在本文件创建时仍在运行，最终状态必须以各自 GitHub Actions 页面为准。不得沿用旧 SHA 的 CI 结果声称新 SHA 已通过。

## 3. 发布手册适用范围

`DEPLOYMENT_READINESS_RUNBOOK_2026-11.md` 是 Cap Reservation/第三方 Outbox 迁移相关的历史发布手册，含有较早日期、旧 PR 编号、旧 CI Run 编号和当时依赖审计结果。它提供的迁移/回滚风险仍需逐项评估，但其中的历史 CI 数字和旧依赖扫描结论不能视为当前状态。

当前总发布门禁以 `docs/RELEASE_GATE_STATUS_2026-11-29.md` 为主；具体业务迁移仍须遵守相应 SQL migration 文档与最新 schema/代码核对结果。

## 4. 仍然有效的生产阻断

截至本次更正：
- 公开 Git tree 仍跟踪 JWT RSA 私钥、Nginx TLS 私钥和两份 GAM 服务账号 JSON。
- 尚无凭据所有者完成轮换/吊销及生产运行时迁移的证据。
- Git 历史秘密清理尚未完成。
- 生产 Ubuntu、MySQL、Redis、备份恢复、迁移中断续跑和回滚演练未获得验收证据。
- 当前仓库已核实的 GitHub Actions 仅为 CI 工作流；尚未确认可执行生产发布的部署工作流。
- main 分支保护尚未取得已启用的核验结果。

不得因为当前 CI 依赖扫描为零或 main CI 通过，就关闭以上阻断或宣布生产上线。

## 5. 操作边界

本次仅核验公开 GitHub 仓库内容和 GitHub Actions 结果；未读取或复制任何私钥/Token 内容，未访问云 IAM、生产服务器、生产数据库、Redis 或第三方账户，未执行密钥吊销、生产迁移、Git 历史重写或部署。
