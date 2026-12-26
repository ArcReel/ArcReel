---
id: remote-access
title: 远程访问与 HTTPS
description: 为私有远程部署的 ArcReel 配置认证、回环绑定、HTTPS 反向代理、SSE 透传或安全隧道。
sidebar_position: 2
---

# 远程访问与 HTTPS {#remote-access}

本文档说明如何把自托管 ArcReel 安全接入私有远程网络。完整安全边界见 [SECURITY.md](https://github.com/ArcReel/ArcReel/blob/main/SECURITY.md) 与 [threat-model.md](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md)。

## 信任边界 {#trust-boundary}

ArcReel 仅支持由单一可信操作员使用的本机或私有远程部署：

- **不要将 `1241` 端口直接暴露到公网**。未加密的明文 HTTP 会泄露登录凭据、JWT 会话与项目素材。
- **不要向互不信任的用户共享同一实例**。ArcReel 不提供租户隔离、角色权限或按用户划分的项目授权。
- **了解 Agent 宿主权限**。内嵌 Agent、本地 ACP 与 `stdio` 第三方 MCP 子进程与 ArcReel 服务以同一操作系统用户运行，权限边界见[会话权限与宿主信任](../guide/agent-engines.md#permissions)。

## 1. 启用并核对认证 {#configure-authentication}

在 Compose 目录的 `.env` 中显式设置强密码和固定 JWT 密钥，确保不要设置 `AUTH_ENABLED=false`：

```dotenv
AUTH_USERNAME=admin
AUTH_PASSWORD=请替换为高强度随机密码
AUTH_TOKEN_SECRET=请替换为 openssl rand -hex 32 生成的密钥
```

保存后在 Compose 目录重建容器，使新配置生效：

```bash
docker compose up -d
```

如需从外部 Agent 接入 `/mcp`，请在「设置 → Agent → 外部接入」创建以 `arc-` 开头的「访问令牌」。`/mcp` 始终要求携带该令牌，即使关闭 Web 登录认证也不允许匿名访问，配置步骤见[外部 Agent 接入](../guide/agent-engines.md#mcp)。

## 2. 将端口收紧到回环或内网 {#bind-to-loopback}

官方 `docker-compose.yml` 默认配置为 `1241:1241`，会把端口发布到宿主机所有网卡。仅在前面加一层反向代理并不会关闭直连路径。

当反向代理与 ArcReel 运行在同一台宿主机时，在 `docker-compose.yml` 中将端口映射改为仅监听回环地址：

```yaml
services:
  arcreel:
    ports:
      - "127.0.0.1:1241:1241"
```

当反向代理运行在同宿主机同一 Docker 网络时，可直接删除 `ports:` 改由容器内部网络转发；当代理位于另一台内网主机时，改绑内网地址（如 `<私网 IP>:1241:1241`）并用宿主机防火墙限定仅放行代理来源。修改或删除 `ports:` 后，回到 Compose 目录执行 `docker compose up -d` 重建容器使端口映射生效。

ArcReel 不校验 HTTP `Host` 头，请务必在反向代理上限定允许的域名（如 Nginx 的 `server_name`）。如果将 `CORS_ORIGINS` 从默认通配符收紧为域名白名单，请一并列入需要直连 `/mcp` 的浏览器型 MCP 客户端来源。

## 3. 配置 HTTPS 反向代理 {#https-reverse-proxy}

反向代理必须满足四项要求：

1. **启用 TLS**，并设置 `X-Forwarded-Proto`、`X-Real-IP` 和 `X-Forwarded-For`。
2. **对 API 与 SSE 关闭代理缓冲**。Agent 对话流与项目事件流依赖 Server-Sent Events，开启缓冲或对 `text/event-stream` 启用压缩都会导致事件卡顿。
3. **调高上传限制与长连接超时**。建议 `client_max_body_size` 至少 2 GB，读写超时设为 `3600s`，满足项目 ZIP 导入、视频上传与长会话需求。
4. **原样透传缓存头**。ArcReel 已按资源类型输出 `Cache-Control`（带版本指纹的媒体与前端构建产物为 `immutable`，入口 HTML 为 `no-store`），代理不要用 `expires` 或 `add_header Cache-Control` 覆盖。

### Nginx 示例 {#nginx-config}

:::warning

HTTPS 仅负责传输加密，ArcReel 的项目媒体路径不经过 Web 登录校验。切勿将以下配置直接暴露在无访问控制的公网 `443` 端口；请将代理监听在 VPN/私网地址，或在代理层叠加独立访问控制（如 Basic Auth、mTLS 或 Zero Trust 鉴权）。

:::

下面的配置将只读媒体路径与 SSE/API 路径分开：媒体路径开启代理缓冲以尽早释放后端连接，其余路径关闭缓冲确保 SSE 实时到达。

```nginx
server {
    listen 443 ssl http2;
    server_name arcreel.example.com;

    ssl_certificate /etc/letsencrypt/live/arcreel.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/arcreel.example.com/privkey.pem;

    client_max_body_size 2g;

    gzip on;
    gzip_vary on;
    gzip_min_length 1024;
    gzip_types text/plain text/css text/markdown application/json application/javascript image/svg+xml;

    location ~ ^/api/v1/(files|global-assets|global-materials)/ {
        proxy_pass http://127.0.0.1:1241;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering on;
        proxy_read_timeout 3600s;
    }

    location / {
        proxy_pass http://127.0.0.1:1241;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

### Caddy 示例 {#caddy-config}

Caddy 会自动申请并续期 Let's Encrypt 证书。使用 `flush_interval -1` 禁用响应缓冲以保证 SSE 实时推送：

```caddyfile
arcreel.example.com {
    reverse_proxy 127.0.0.1:1241 {
        flush_interval -1
        transport http {
            read_timeout 1h
            write_timeout 1h
        }
    }
}
```

## 4. 使用 VPN 或安全隧道 {#vpn-and-tunnels}

如果不想在服务器上开放公网 `443` 端口，可将 ArcReel 保持在 `127.0.0.1:1241` 并通过私有网络接入：

- **Tailscale 或 WireGuard**：在服务器与个人电脑加入同一私网，使用 `tailscale serve` 提供自动 HTTPS 转发，或通过私网 TLS 代理访问。
- **Cloudflare Tunnel**：在宿主机运行 `cloudflared` 指向 `http://127.0.0.1:1241`，并结合 Cloudflare Access 限制访问账号。注意确认隧道策略未截断长连接 SSE，且单次上传大小满足你的项目备份体积需求。

## 5. 验收检查 {#verify-remote-setup}

1. 从外部主机测试直连 `http://<服务器公网IP>:1241/health`，确认连接被拒绝或超时。
2. 通过 `https://arcreel.example.com/health` 确认返回 HTTP 200。
3. 在浏览器打开 HTTPS 地址完成登录，新建或打开一个项目，向 Agent 发送一条简短消息，确认回复逐字流式输出且不会在 60 秒后断连。
4. 如需使用远程 `/mcp`，确认外部客户端在配置 `arc-` 令牌后可正常调用 `list_projects`。
