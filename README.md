# Platform 广告后台管理系统

Platform 是面向广告投放与转化归因场景的后台管理系统，包含广告主/渠道管理、转化与 Postback、CPL 扣量、CPS 多对多上下游绑定、财务金额/币种快照、定时任务和管理端前端。

## 技术栈

- 后端：Python 3.11（项目依赖目标兼容 Python 3.10–3.13）、FastAPI、SQLAlchemy Async
- 数据库：MySQL 8.0.16+（InnoDB；CHECK 约束必须由数据库实际执行）
- 缓存/队列辅助：Redis 7.x
- 前端：Vue 3、Vite 7、Element Plus、Pinia
- 生产运行：Ubuntu、systemd、Gunicorn/Uvicorn、Nginx
- 生产部署不依赖 Docker；CI 中的 MySQL/Redis 容器仅用于隔离测试。

## 仓库结构

| 路径 | 说明 |
|---|---|
| `app/` | FastAPI 后端、业务服务、模型、调度任务 |
| `frontend/` | Vue 管理端 |
| `sql/migrations/` | 增量数据库迁移脚本 |
| `app/db/migrations/manifest.py` | 显式迁移清单与 SHA-256 校验 |
| `tests/` | 单元测试、MySQL/Redis 集成测试 |
| `systemd/` | API、Scheduler、Migration systemd unit |
| `nginx/` | Nginx 站点配置 |
| `docs/` | 业务设计、审计、生产发布/回滚手册 |

## 本地开发

建议 Windows 11 或 Ubuntu 使用 Python 3.11；前端建议 Node.js 22 LTS（满足 Vite 7 的最低版本要求）。

### 后端

Windows PowerShell：

```powershell
py -3.11 -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

根据本机 MySQL/Redis 修改本地 `.env`。不要将真实密码、Token、私钥或第三方凭据提交到 Git。

启动本地 API：

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8960 --reload
```

### 前端

```powershell
cd frontend
npm ci
npm run dev
```

常用检查：

```powershell
npm run lint
npm run build
```

### 数据库迁移

所有数据库变更必须使用 `sql/migrations/` 中登记的增量迁移，并通过 manifest 校验。不要对已有数据库直接执行完整建库基线 `sql/platform.sql`，也不要用 ORM `create_all()` 替代生产迁移。

`validate` 是离线检查，不需要数据库连接；`status` / `apply` 必须同时提供 `MIGRATION_DATABASE_URL` 和 `DATABASE_URL`，两者指向同一 MySQL 服务器与数据库，但必须使用不同的数据库账号。生产通过 systemd LoadCredential 注入；本地只在当前进程环境变量中临时设置，不要把生产 DSN 写入 `.env` 或 shell 历史。

```bash
python -m app.db.migrations validate
python -m app.db.migrations status
```

只有在目标数据库、备份和迁移审批都已准备好时，才执行：

```bash
python -m app.db.migrations apply
```

生产环境由 `Platform-migrate.service` 通过 systemd LoadCredential 读取数据库凭据并执行迁移；不要把生产 DSN 放入 shell 命令行或普通 .env。

## 测试与代码质量

后端完整测试：

```bash
pytest -q
python -m compileall app -q
```

前端检查：

```bash
cd frontend
npm ci
npm run lint
npm run build
```

CI 还会运行隔离 MySQL/Redis 集成测试、依赖兼容/漏洞审计和 Playwright Mock API 浏览器 E2E。CI 通过只代表对应提交在隔离环境通过，不代表生产数据库迁移或真实下游验收完成。

## Ubuntu 生产运行

生产服务采用 systemd，不使用 Docker。现有 unit：

- `systemd/Platform-migrate.service`：一次性迁移 gate
- `systemd/Platform-backend.service`：API 服务（8960）
- `systemd/Platform-scheduler.service`：独立 Scheduler（默认单进程）

unit 当前假设应用目录为 `/data/Platform`，生产数据库凭据由 root 管理的文件提供给 systemd LoadCredential。上线前必须按目标服务器实际路径、用户权限、MySQL/Redis 版本、Nginx 域名/TLS、磁盘/备份策略核对，不能直接复制 unit 后跳过预检。

生产发布与回滚请先阅读：

- `docs/DEPLOYMENT_READINESS_RUNBOOK_2026-11.md`
- `docs/CPS_PRODUCTION_ROLLOUT_RUNBOOK_2026-12-01.md`
- `docs/CPS_TARGET_SNAPSHOT_ENCRYPTION_RUNBOOK_2026-12-02.md`
- `docs/CPS_RETRY_OUTBOX_FENCING.md`
- `docs/CPS_CONTROLLED_RETRY_OUTBOX.md`

## CPS 受控补发安全状态

CPS 补发采用独立 Attempt / Outbox / Audit，不复用普通 Postback 队列。Worker 默认关闭，租约采用 token、owner、fencing epoch 与 120 秒硬截止；发送结果不确定或租约过期时停车为 `unknown`，不自动重发。

**当前代码已合并 main，但这不等于已生产上线。** 生产迁移、密钥配置/轮换、真实下游逐笔对账、MySQL 并发/崩溃故障注入、备份恢复演练和财务/运维放量审批仍需完成。未经批准不得设置 `CPS_CONTROLLED_RETRY_WORKER_ENABLED=true`。

## 分支与合并约定

`main` 是唯一长期正式分支。修复通过短期分支和 Pull Request 合并；PR 合并后清理临时分支。未经最新 Full Audit CI 和 Emergency Security CI 验证，不合并到 main。
