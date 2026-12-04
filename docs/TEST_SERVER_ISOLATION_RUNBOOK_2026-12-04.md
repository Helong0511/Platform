# 测试服务器隔离部署盘点与操作规范（2026-12-04）

## 1. 目的与安全边界

本文记录广告后台 `Platform` 在共享 Ubuntu 测试服务器上的隔离部署要求。服务器同时运行其他项目，任何部署都必须以“不影响既有业务”为第一原则。

**当前状态：仅完成只读盘点，尚未部署 Platform。** 本文不表示服务器已完成项目验收或生产上线。

禁止事项：

- 不得停止、重启或修改现有 `aggrelay-go.service`、Nginx、PostgreSQL、Redis 或其他系统服务。
- 不得覆盖现有 Nginx 配置、证书、站点目录或 systemd unit。
- 不得对共享 Redis 执行 `FLUSHALL`、`FLUSHDB`，不得删除或修改未知键。
- 不得对现有 PostgreSQL 数据库执行迁移、清库、改角色、改密码或修改全局配置。
- 不得在旧数据库上直接运行 `sql/platform.sql` 或 migration apply。
- 不得使用 `chmod -R 777` 放宽项目目录权限；不得把密码、私钥、Token、完整 DSN 写入文档、终端回显或聊天。
- 不得因 Platform 部署而重启整机、升级系统包或更改 SSH/防火墙策略。


## 1.1 用户对测试/生产边界的最新确认（2026-12-04）

用户已明确说明：

- 本机（`43.159.228.15`，SSH 用户 `ubuntu`）是**测试服务器**，不是正式生产服务器。
- Platform 测试项目目录目标为 `/data/Platform`；执行任何覆盖、更新或清理前，仍必须检查该目录现状、Git 工作区和运行进程，保留未知文件及未提交修改。
- 测试服务器使用的域名**不是**正式生产域名 `btfrx.online`。正式生产域名为 `btfrx.online`；测试域名需从当前 Nginx/DNS 配置或用户后续确认中核实，禁止猜测。
- 测试数据库是生产数据的独立副本，用户允许在测试副本上进行受控 DDL/DML、迁移、回滚、恢复和功能验证；这不构成对正式生产数据库的操作授权。
- 允许为 Platform 测试开展必要的隔离部署和真实环境验证，但不得停止、覆盖或修改同机其他项目（包括 Aggrelay）的服务、数据库、Redis 数据、Nginx 站点或证书。
- 本文第 2 节的主机资源、服务、数据库、域名和目录信息是此前人工盘点的**历史快照**，不代表当前实时状态。尤其是此前“未发现 `/data/Platform`”的结论必须通过新一轮盘点更新，不得据此认定目录现在仍不存在。
- 测试域名、测试数据库连接、回调地址、Cookie Domain、CORS、OAuth 回调、支付/第三方凭据必须与生产隔离。任何生产域名切换、DNS 修改或生产部署均不在本次测试授权范围内。

因此，安全原则应解释为：**允许修改 Platform 专用测试副本和隔离资源；禁止触碰生产资源及同机其他项目资源。** 在实际执行迁移前仍须确认目标数据库确属 Platform 测试副本，并完成备份/恢复验证。

## 2. 2026-12-04 只读盘点结果

本节仅记录本次人工执行只读命令得到的快照，后续部署前必须重新检查，不能把快照当作实时状态。

| 项目 | 盘点结果 |
|---|---|
| 操作系统 | Ubuntu 22.04.5 LTS，Jammy |
| 内核 | Linux 5.15.0-190-generic，x86_64 |
| CPU | 4 vCPU |
| 内存 | 约 3.6 GiB；第一次盘点 available 约 3.0 GiB；未配置 Swap |
| 根分区 | ext4，50 GB；第一次盘点可用约 39 GB |
| Nginx | active，监听 TCP 80/443 |
| PostgreSQL | PostgreSQL 16，监听 127.0.0.1:5432 |
| PostgreSQL 数据库 | `aggrelay`、`postgres`（模板库已排除） |
| PostgreSQL 可登录角色 | `aggrelay_api`、`postgres` |
| Redis | 监听 127.0.0.1:6379；本次 INFO 命令未输出版本/内存字段，Redis 状态仍需补查 |
| 其他 API | `aggrelay-go.service`，监听 127.0.0.1:18080 |
| 现有项目目录 | `/data/Aggrelay`，属主/属组 `aggrelay:aggrelay` |
| 现有项目子目录 | `backups`、`bin`、`files`、`logs`、`go`、`.cache`、`.config` |
| 现有服务用户 | `aggrelay` |
| 现有 systemd 限制 | `GOMEMLIMIT=384MiB`、`GOMAXPROCS=2`、`MemoryHigh=512M`、`MemoryMax=768M`、`LimitNOFILE=8192` |
| 现有站点 | Nginx 配置摘要显示域名 `yh-ad.com`、网站目录 `/var/www/aggrelay`、代理目标 `127.0.0.1:18080` |
| Platform 目录 | 两次盘点均未发现 `/data/Platform` |

当前运行服务还包括 cron、ntp、ssh、systemd、PostgreSQL 16、Redis、Nginx、aggrelay-go 等。不得将它们视为 Platform 专属服务。



## 2.1 与 Platform 当前技术栈的关键差异（已核对 main）

仓库当前 `README.md`、`requirements.txt`、`systemd/Platform-backend.service`、`systemd/Platform-scheduler.service` 和 `systemd/Platform-migrate.service` 已核对：

- Platform 后端使用 Python 3.10–3.13、FastAPI、SQLAlchemy Async。
- 数据库明确要求 **MySQL 8.0.16+ / InnoDB**；数据库驱动为 `aiomysql` / `pymysql`。
- 缓存/队列辅助要求 Redis 7.x。
- 前端为 Vue 3 / Vite 7，README 建议 Node.js 22 LTS。
- 生产运行方式为 Ubuntu + systemd + Gunicorn/Uvicorn + Nginx；不使用 Docker。
- 当前生产 unit 默认使用 `/data/Platform`、`www-data`、`/etc/platform/` 下的凭据路径；这些配置不能未经改造直接部署到共享测试服务器。
- 当前服务器盘点只发现 PostgreSQL 16，活动服务清单中没有 MySQL 服务，监听端口清单中没有 TCP 3306；不能把 PostgreSQL 当作兼容替代品。

**因此，当前测试服务器还不具备直接运行 Platform 的数据库条件。** 若要继续使用该机，必须先评估是否能在不影响 Aggrelay 的前提下，提供独立 MySQL 8 测试实例及其内存/磁盘预算。Redis 版本和内存信息也尚未确认。未经资源评估和明确授权，不得安装或启动 MySQL/Redis 新实例。



## 2.2 第二轮只读检查补充

用户随后补充的只读检查结果：

- 未发现 `mysql`、`mysqld` 命令，也未发现 MySQL/MariaDB systemd unit 或安装包输出；当前没有证据表明 MySQL Server 已安装。
- Python 为 3.10.12，满足 Platform README 声明的 Python 3.10–3.13 范围。
- Node.js 为 20.20.2、npm 为 10.8.2；低于 README 建议的 Node.js 22 LTS。不能在共享服务器上直接升级全局 Node；应在独立构建环境构建前端静态资源，或采用独立 Node 22 安装路径并评估资源。
- Redis `PING` 和 `INFO` 均返回 `NOAUTH Authentication required`。这表示 Redis 要求认证，不表示 Redis 宕机；版本、内存、ACL/访问策略仍未核实。不要尝试猜测密码、读取配置秘密或回显认证凭据。
- PostgreSQL `shared_buffers=256MB`、`max_connections=60`。Platform 不使用 PostgreSQL，因此这些参数不能满足其 MySQL 依赖。
- 进程 RSS 快照中 Aggrelay API 约 30 MiB、PostgreSQL 主进程约 36 MiB；单次 RSS 不能代表服务完整峰值或安全余量。

**资源结论更新：** 这台机器没有 MySQL，Node 版本也不是 README 推荐版本；Redis 认证信息未知。虽然 Python 版本兼容，但目前仍不具备可直接部署 Platform 的完整条件。尤其不应在这台仅约 3.6 GiB RAM、无 Swap 且承载其他项目的主机上未经压测就安装 MySQL 并启动 Platform 全套 worker。

## 3. 部署前必须重新盘点

以具备必要权限的运维账号执行；这些命令只读取状态：

```bash
hostname
date -Is
nproc
free -h
df -hT
sudo ss -lntup
systemctl list-units --type=service --state=running --no-pager
sudo find /data -maxdepth 2 -mindepth 1 -type d -printf '%M %u:%g %p\\n' | sort
sudo systemctl cat aggrelay-go.service
ls -lah /etc/nginx/sites-enabled/ /etc/nginx/conf.d/
sudo nginx -T 2>/dev/null | grep -E '^[[:space:]]*(listen|server_name|root|proxy_pass)[[:space:]]' | sort -u
sudo -u postgres psql -X -Atc "SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname;"
sudo -u postgres psql -X -Atc "SELECT rolname FROM pg_roles WHERE rolcanlogin = true ORDER BY rolname;"
redis-cli INFO server | grep -E 'redis_version|uptime_in_seconds'
redis-cli INFO memory | grep -E 'used_memory_human|maxmemory_human'
```

不要输出 `.env`、进程完整环境、数据库凭据、Redis 键值、TLS 私钥或 SSH 私钥。若命令输出意外包含秘密，应先在本机脱敏再分享。

## 4. Platform 隔离部署原则

在确认仓库部署文档、运行方式、数据库类型、实际域名及服务器剩余资源之前，不得执行安装或启动操作。

建议隔离边界（具体值须经端口复查和部署设计后确定）：

- 项目文件：独立目录，例如 `/data/platform-test`，不得复用或覆盖其他项目目录。
- Linux 运行身份：专用无登录系统用户；代码、配置、日志、上传目录分离权限。
- systemd：使用独立 unit，例如 `platform-test.service`；不得修改 `aggrelay-go.service`。
- 应用监听：仅绑定 `127.0.0.1`，使用重新核实空闲的独立端口；禁止直接占用 80/443/18080。
- Nginx：新增独立站点文件和独立 server_name；先执行 `nginx -t`，确认只影响新增配置后再 reload。不得替换现有站点文件。
- PostgreSQL：先盘点数据库、角色、连接数、磁盘与内存预算；经批准后为测试实例创建独立数据库和最小权限角色。不得复用 `aggrelay` 数据库或 `aggrelay_api` 角色，不得修改全局参数。
- Redis：优先为测试实例分配独立 Redis 实例；若资源不足且确需共享，必须先确认应用支持独立 key prefix、独立 ACL 用户、内存上限和 eviction 策略。不得清理共享 Redis。
- 日志和上传：使用独立目录并设置容量/保留策略，避免日志或上传文件耗尽共享磁盘。
- 域名：必须由运维人员确认专用测试域名及 DNS 指向；不能将现有 `yh-ad.com` 或旧项目域名擅自改作 Platform 域名。

## 5. 资源预算与保护

该服务器约 3.6 GiB 内存且无 Swap，已运行 PostgreSQL、Redis、Nginx 和其他 API。Aggrelay 的 systemd 限制最高为 768 MiB，但这不是系统空闲内存的完整统计；部署前仍需读取各进程实际 RSS、PostgreSQL 配置/连接数和 Redis 内存信息。

不要按空白服务器规划资源，也不要直接启动全部后台 worker。必须保留系统与既有项目的安全余量；若无法证明不会争抢资源，应改用独立测试主机或暂缓部署。

初次验证应采用单实例、低并发、受限 worker、有限连接池和明确的 CPU/内存/文件描述符上限。任何资源限制都应通过 systemd 独立 unit 配置，不得修改其他项目的 unit。

## 6. 部署、验收与回滚顺序

1. 完成第 3 节盘点并保存脱敏结果。
2. 阅读仓库 README、部署文档、依赖清单、迁移说明和启动命令，确认 Platform 实际使用的数据库与服务组件；不得根据服务器已有 PostgreSQL 推断项目一定使用 PostgreSQL。
3. 确认专用测试域名、DNS、证书方案、空闲端口、目录、运行用户及资源预算。
4. 对任何新建数据库先做独立备份与恢复验证；禁止连接或修改未知业务库。
5. 从已核验的 `main` SHA 部署到独立目录，记录 SHA、构建信息和配置版本。
6. 先启动单实例并做本机健康检查；再通过独立 Nginx 站点做 HTTP/TLS 验证。
7. 验证登录、角色权限、核心 API、任务调度、Postback、CPS、扣量、日志、异常恢复及资源消耗。
8. 回滚只允许停止/回退 Platform 自己的 unit 和站点文件；不得触碰其他项目服务或共享数据。
9. 测试完成后形成测试报告，区分代码测试、共享测试服务器验证和正式生产验收。

## 7. 当前阻断项

- `/data/Platform` 在盘点时不存在，尚未创建或部署。
- Redis INFO 命令没有返回所需版本与内存字段，需确认是否启用了 Redis ACL/认证，不能为了排查而回显密码。
- Platform 实际数据库依赖、部署命令、所需后台 worker 和资源预算必须以仓库当前 `main` 代码及文档为准。
- 专用测试域名尚未确认；当前已发现的 `yh-ad.com` 属于现有站点，不能擅自复用。
- 未执行任何数据库迁移、凭据轮换、Nginx reload、systemd restart 或生产部署。

**结论：当前服务器适合继续做隔离可行性评估；在完成 Redis 状态核实、Platform 部署依赖审查和域名确认之前，不应直接安装或启动 Platform。**
