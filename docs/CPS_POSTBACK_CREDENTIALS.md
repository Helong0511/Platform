# CPS 下游 Postback 认证凭据配置

## 安全原则

- 数据库只保存 `postback_auth_credential_ref` 和 `postback_auth_credential_version`，不保存认证密钥明文。
- 首次 CPS 决策时，系统读取独立凭据文件，计算认证 Header 的 SHA-256 指纹，并把指纹与目标 URL、HTTP 方法、模板版本一起写入 AES-GCM 加密目标快照。
- Worker 只按快照中的引用和版本读取凭据，并重新计算指纹。引用不存在、版本不存在、密钥内容被同版本替换、文件权限不安全或指纹不匹配时，都会在 HTTP 请求前停车。
- 认证 Header 请求不跟随 HTTP 重定向，避免凭据被转发到另一个主机。收到 3xx 不会被当成成功；CPS 结果保持 unknown 并等待人工核对。
- 凭据文件不进入 Git、不写入普通日志、不通过管理 API 返回。

## 文件格式

在生产服务器创建一个独立 JSON 文件，例如：

`/etc/platform/secrets/cps-postback-credentials.json`

内容结构：

```json
{
  "vault://publisher/123": {
    "2026-12": {
      "headers": {
        "Authorization": "Bearer REPLACE_WITH_REAL_SECRET",
        "X-Api-Key": "REPLACE_WITH_REAL_API_KEY"
      }
    }
  }
}
```

- 顶层键是 Publisher 的认证凭据引用。
- 第二层键是不可变凭据版本。
- 每个版本只允许配置 HTTP Header，不支持把认证信息拼入 URL query。
- 配置认证凭据的目标 URL 必须使用 HTTPS，禁止 URL userinfo（用户名/密码）；认证请求不跟随重定向。
- Header 名称不能重复（大小写不敏感），禁止 Host、Content-Length、Cookie、Connection 等危险/逐跳 Header。
- 同一版本的 Header 内容不得原地修改。轮换时新增版本键，保留旧版本，直到引用它的历史 CPS 决策不再需要重放/核对。

## Linux 权限与 systemd

使用运行平台服务的专用用户拥有该文件，并限制为仅文件所有者可读写：

```bash
sudo install -d -o platform -g platform -m 0700 /etc/platform/secrets
sudo install -o platform -g platform -m 0600 /dev/null /etc/platform/secrets/cps-postback-credentials.json
sudoedit /etc/platform/secrets/cps-postback-credentials.json
sudo stat -c '%a %U:%G' /etc/platform/secrets/cps-postback-credentials.json
```

在平台 API/Worker 对应的 systemd EnvironmentFile 或服务环境中设置：

```ini
CPS_POSTBACK_CREDENTIALS_FILE=/etc/platform/secrets/cps-postback-credentials.json
```

修改 systemd 环境后按现有发布流程重启对应服务。不要把 JSON 内容写进 `.env`、服务启动参数或部署日志。

## 凭据轮换步骤

1. 在受控凭据文件中新增一个新版本，不覆盖旧版本。
2. 通过管理员 Publisher 配置 API 更新 `postback_auth_credential_version`；认证引用和版本必须成对提交。
3. Publisher 目标配置版本会原子递增；新 CPS 决策绑定新版本及其内容指纹。
4. 旧 CPS 决策继续引用旧版本。旧版本在仍有未完成决策、unknown 核对或审批记录时必须保留。
5. 只有完成历史记录对账和保留期审查后，才可按运维审批流程移除旧凭据版本。

## 故障行为

- 文件缺失、JSON 无效、权限过宽、引用/版本不存在、Header 不合法：首次决策不能获得有效加密目标快照，决策停车。
- 文件中同一版本的秘密内容被修改：Worker 指纹不匹配，HTTP 前停车。
- 请求使用认证 Header 且收到 3xx：不跟随重定向，CPS 状态按 unknown 处理，禁止自动重发。
- 不要通过清空认证引用、重置决策状态或手工插入普通 Postback 队列绕过保护。

> 本文只说明凭据解析和注入配置。受控补发 Outbox Worker、租约 fencing、发送结果回写和真实下游验收仍需独立完成；未完成前 approved Outbox 不会自动发送。
