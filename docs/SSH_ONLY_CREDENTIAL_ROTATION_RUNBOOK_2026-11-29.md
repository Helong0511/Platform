# SSH-only 生产凭据轮换执行手册（2026-11-29）

## 目标与权限边界

当前只有 Ubuntu 生产服务器 SSH 权限，未确认拥有 Google Cloud IAM 控制台或 IAM API 写权限。SSH 登录不等于 IAM 管理权限。先做只读盘点；仅当服务器现有 gcloud 身份明确具备所需权限时，才可通过 gcloud 创建/吊销 GAM 服务账号密钥。

禁止将私钥、GAM JSON、JWT token、.env 或 systemd 环境变量值复制到聊天、工单或终端回显。不要先删除仓库密钥文件，不要在新凭据迁移验证前重写 Git 历史。

## 1. 只读盘点

以下命令只检查服务与配置来源，不输出环境变量值：

    date -u
    hostname
    sudo systemctl --no-pager --type=service --state=running | grep -Ei 'platform|gunicorn|scheduler|nginx|redis'
    sudo nginx -t
    sudo systemctl list-unit-files --type=service | grep -Ei 'platform|gunicorn|scheduler'

对实际 API 和 scheduler unit 分别执行，将占位符替换为真实服务名：

    UNIT='实际服务名.service'
    sudo systemctl show "$UNIT" -p FragmentPath -p User -p Group -p WorkingDirectory -p EnvironmentFiles -p LoadCredential -p LoadCredentialEncrypted

下面的变量名枚举命令只输出环境变量名称。重点核对 PRODUCTION_ENV、JWT_ALGORITHM、RSA_PRIVATE_KEY_PATH、RSA_PUBLIC_KEY_PATH、RSA_PRIVATE_KEY、RSA_PUBLIC_KEY、CREDENTIALS_DIRECTORY 是否存在，绝不回显值。不要用 `tr ' ' '\n'` 拆分 Environment 字符串，因为带空格的值可能被拆成额外片段。可在管道内解析并只打印键名：

    sudo systemctl show "$UNIT" -p Environment --value |
      python3 -c 'import shlex,sys; print("\n".join(sorted({item.split("=",1)[0] for item in shlex.split(sys.stdin.read()) if "=" in item})))'

该命令不会把环境变量值打印到终端；EnvironmentFiles 路径仍需单独检查，读取文件时也只能输出键名。

本仓库当前 JWT 使用 RS256 单一私钥签名、单一公钥验签，没有 kid/多公钥 key ring。换钥后旧 access/refresh token 将不能由新公钥验签，用户需要重新登录。生产环境 RSA 密钥路径必须为绝对路径且位于仓库外；私钥权限不得向 group/other 开放；生产缺失密钥时 fail-closed。

## 2. JWT RSA 密钥轮换

先确认 API、scheduler、后台 worker 的运行账号。以下以 www-data 为例；若实际账号不同，必须调整属组与访问权限。

    sudo install -d -o root -g root -m 0711 /etc/platform/credentials
    sudo sh -c 'umask 077; openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out /etc/platform/credentials/jwt_private_2026.pem'
    sudo openssl pkey -in /etc/platform/credentials/jwt_private_2026.pem -pubout -out /etc/platform/credentials/jwt_public_2026.pem
    sudo chown www-data:www-data /etc/platform/credentials/jwt_private_2026.pem
    sudo chown root:root /etc/platform/credentials/jwt_public_2026.pem
    sudo chmod 0600 /etc/platform/credentials/jwt_private_2026.pem
    sudo chmod 0644 /etc/platform/credentials/jwt_public_2026.pem

示例中私钥归 API/scheduler 实际运行账号 www-data 所有，权限为 0600；顶层目录由 root:root 持有并设为 0711（仅允许已知路径遍历，不允许列目录或写入）；必须先核实每个 unit 的真实运行 UID/GID。若 API 与 scheduler 使用不同 UID，不要建立“共享组可读私钥”方案：当前代码要求私钥文件任何 group/other 权限位均为 0（mode & 0077 必须为 0），组可读会被拒绝。应在服务器本机为每个不同运行 UID 分别安装同一密钥对的独立副本，私钥文件分别归对应服务 UID 所有并设为 0400（或 0600），父目录由 root 持有、对应服务组仅有遍历权限且无写权限；每个 systemd unit 指向自己的绝对路径。相同 UID 的多个服务可以共用该 UID 的副本。不要让服务账号拥有父目录写权限，避免其替换密钥文件。密钥不得存放在 /data/Platform 仓库目录中。

不同 UID 的服务按以下模板分别执行（先用 `id "$SERVICE_USER"` 确认用户确实属于 `SERVICE_GROUP`；每个服务使用独立目录和路径）：

    SERVICE_USER='实际服务用户'
    SERVICE_GROUP='该服务的专用组或主组'
    SERVICE_DIR="/etc/platform/credentials/实际服务名"
    sudo install -d -o root -g "$SERVICE_GROUP" -m 0710 "$SERVICE_DIR"
    sudo install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0400 /root/jwt_private_new.pem "$SERVICE_DIR/jwt_private.pem"
    sudo install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0400 /root/jwt_public_new.pem "$SERVICE_DIR/jwt_public.pem"
    sudo stat -c '%a %U:%G %n' "$SERVICE_DIR" "$SERVICE_DIR/jwt_private.pem" "$SERVICE_DIR/jwt_public.pem"

目录 0710 表示 root 可管理目录，服务组只有遍历权限、不能列目录或写入；密钥文件 0400 仅服务 UID 可读且不可写。完成后分别配置每个 unit 的 RSA_PRIVATE_KEY_PATH / RSA_PUBLIC_KEY_PATH，重启并逐个验证。不要把 SERVICE_USER 或 SERVICE_GROUP 未确认的占位值直接复制执行。

验证新公私钥配对，只输出公钥指纹：

    sudo openssl pkey -in /etc/platform/credentials/jwt_private_2026.pem -pubout -outform DER | sha256sum
    sudo openssl pkey -pubin -in /etc/platform/credentials/jwt_public_2026.pem -outform DER | sha256sum

两行 SHA-256 必须一致。切换前确认所有签发与验签实例使用同一密钥对，备份 systemd 配置（备份 root-only），将 RSA_PRIVATE_KEY_PATH / RSA_PUBLIC_KEY_PATH 指向仓库外新文件，保持 JWT_ALGORITHM=RS256。不要用密钥内容环境变量绕过文件权限管理。

在维护窗口切换并重启所有相关服务。验证启动日志、登录、受保护 API、刷新 token、登出/黑名单校验。预先通知用户重新登录。旧私钥已在公开仓库出现，不应作为常规回滚选项；回滚旧密钥会重新启用已暴露凭据。

## 3. TLS 证书核验与轮换

仓库 Nginx 配置 nginx/btfrx.online/nginx.conf 指向 Certbot 路径：
- /etc/letsencrypt/live/client.btfrx.online/fullchain.pem
- /etc/letsencrypt/live/client.btfrx.online/privkey.pem

仓库中的 nginx/btfrx.online/client.btfrx.online.key 是否仍在线上使用，必须在服务器核验。

只读检查：

    sudo certbot certificates
    sudo nginx -T 2>/dev/null | grep -E 'server_name|ssl_certificate(_key)? '
    sudo openssl x509 -in /etc/letsencrypt/live/client.btfrx.online/fullchain.pem -noout -subject -issuer -dates
    sudo openssl x509 -in /etc/letsencrypt/live/client.btfrx.online/fullchain.pem -pubkey -noout | openssl pkey -pubin -outform DER | sha256sum
    sudo openssl pkey -in /etc/letsencrypt/live/client.btfrx.online/privkey.pem -pubout -outform DER | sha256sum

证书公钥与当前 Certbot 私钥导出的公钥指纹必须一致。判断仓库私钥是否匹配线上证书：

    sudo openssl pkey -in /data/Platform/nginx/btfrx.online/client.btfrx.online.key -pubout -outform DER | sha256sum

如果指纹相同，仓库私钥与当前证书匹配，必须轮换；如果不同，也不能仅凭不同就断言它已废弃，仍需检查旧站点、旧部署与备份。

若匹配或无法证明已废弃：先 root-only 备份 Certbot lineage 元数据和 Nginx 配置；通过 Certbot 为 client.btfrx.online 重新签发，明确使用新私钥，不使用复用旧私钥的选项；执行 nginx -t 成功后再 reload Nginx；从外部客户端验证证书链、有效期、TLS 握手和 HTTP→HTTPS 跳转；验证自动续期。完成后按 CA 支持的流程吊销/废弃旧证书。不要手工覆盖 /etc/letsencrypt 文件或删除 Certbot lineage。

## 4. GAM 服务账号密钥

生产代码支持 GAM_SECRETS_DIR 指向仓库外绝对路径；目录/JSON 文件权限应分别限制为 0700/0600。生产路径解析可将数据库中的旧相对路径 secrets/gam-*.json 映射到外部目录。

只读检查，不显示 JSON 内容：

    sudo find /data/Platform/secrets -maxdepth 1 -type f -name 'gam-*.json' -printf '%m %u:%g %f\n'
    command -v gcloud || true
    gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null

检查服务单元环境变量时只输出变量名，不输出值。不要执行 cat、jq . 或把 JSON 上传聊天。

若需在服务器本地提取非秘密标识，只提取 client_email/project_id，绝不读取/打印 private_key：

    for f in /data/Platform/secrets/gam-*.json; do
      [ -f "$f" ] || continue
      SA_EMAIL=$(sudo jq -r '.client_email' "$f")
      PROJECT_ID=$(sudo jq -r '.project_id' "$f")
      KEY_ID=$(sudo jq -r '.private_key_id' "$f")
      printf '检查服务账号：%s（项目：%s，Key ID：%s）\n' "$SA_EMAIL" "$PROJECT_ID" "$KEY_ID"
      gcloud iam service-accounts keys list --iam-account="$SA_EMAIL" --project="$PROJECT_ID" --managed-by=user --format='table(name.basename(),validAfterTime,validBeforeTime,disabled)'
    done

如果没有活动 gcloud 身份、出现 PERMISSION_DENIED，或无法确认 key ID 与当前 JSON 的对应关系，停止 IAM 写操作，联系 Google Cloud 项目所有者/管理员。不得借用应用服务账号私钥冒充管理员身份。

只有确认当前 gcloud 身份具有 IAM 写权限时才继续：为服务账号创建新 key，写入仓库外 GAM_SECRETS_DIR；目录 0700、文件 0600，属主/属组仅允许 scheduler 读取；设置 scheduler 的 GAM_SECRETS_DIR 并重启；验证每个 GAM 网络的报表任务成功认证和拉取；最后再次核对旧 key ID 不再被任何实例使用，再吊销对应旧 key。若没有 IAM 写权限，迁移文件不等于旧 key 已吊销。

## 5. 仓库清理与历史重写顺序

只有 JWT/TLS/GAM 新凭据已部署并通过运行验证后，才在独立 PR 中移除 Git 跟踪的旧文件：
- keys/private_key.pem
- nginx/btfrx.online/client.btfrx.online.key
- secrets/gam-23347342743.json
- secrets/gam-23348711678.json

保留公钥/证书链文件的必要性审查；公钥不是私钥，不应盲目删除。确认生产部署不再从仓库目录加载，.gitignore 覆盖私钥和 GAM JSON，并通过安全扫描与完整 CI。

Git 历史重写必须单独安排：冻结仓库写入、备份 refs、清点分支/tag/Fork/部署克隆/CI 缓存、协调协作者，再清理所有受影响 refs 并重新扫描。历史重写不能撤回第三方已有克隆。

## 6. 验收记录

每项只记录非秘密信息：UTC 时间、操作人/审批人、服务名称、公钥指纹或证书序列号、凭据文件路径/属主/权限、systemd unit 重启结果、登录/刷新/API/TLS/GAM 验证结果、旧凭据吊销时间及官方平台确认。

在 JWT、TLS、GAM 真实轮换证据、其他历史暴露凭据评估、Git 历史清理和生产基础设施验收完成前，不得判定项目可安全上线。
