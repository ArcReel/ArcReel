---
id: remote-access
title: Remote access and HTTPS
description: Configure authentication, loopback binding, HTTPS reverse proxies with SSE pass-through, or a VPN tunnel for a private remote ArcReel instance.
sidebar_position: 2
---

# Remote access and HTTPS {#remote-access}

This guide explains how to access a self-hosted ArcReel instance over a private remote network. For the full security boundary, see [SECURITY.md](https://github.com/ArcReel/ArcReel/blob/main/SECURITY.md) and [threat-model.md](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md).

## Trust boundary {#trust-boundary}

ArcReel supports local or private remote deployments operated by one trusted user:

- **Never expose port `1241` directly to the Internet.** Plain HTTP exposes login credentials, JWT tokens, and project media.
- **Do not share one instance among mutually untrusted users.** ArcReel does not provide tenant isolation, role-based access control, or per-user project authorization.
- **Review Agent host trust.** Embedded Agents, local ACP binaries, and `stdio` third-party MCP subprocesses run as the same operating-system user as ArcReel. See [Session permissions and host trust](../guide/agent-engines.md#permissions).

## 1. Enable and verify authentication {#configure-authentication}

Set a strong password and a fixed JWT signing secret in your Compose `.env` file, and make sure `AUTH_ENABLED=false` is not set:

```dotenv
AUTH_USERNAME=admin
AUTH_PASSWORD=replace-with-a-strong-password
AUTH_TOKEN_SECRET=replace-with-output-from-openssl-rand-hex-32
```

Recreate the container from the Compose directory so the new environment takes effect:

```bash
docker compose up -d
```

To connect external Agents to `/mcp`, create an `arc-` access token under **Settings → Agent → External access**. The `/mcp` endpoint always requires an `arc-` token, even if web login is disabled. See [External Agent MCP setup](../guide/agent-engines.md#mcp).

## 2. Bind ArcReel to loopback or a private network {#bind-to-loopback}

The default `docker-compose.yml` publishes `1241:1241` on every host interface. Adding a reverse proxy in front of ArcReel does not close direct access to that port.

When the reverse proxy runs on the same host, bind ArcReel to loopback in `docker-compose.yml`:

```yaml
services:
  arcreel:
    ports:
      - "127.0.0.1:1241:1241"
```

When the proxy shares a Docker network on the same host, remove the `ports:` block and route over the container network. When the proxy runs on another private host, bind port `1241` to a private LAN address (such as `<private-ip>:1241:1241`) and restrict access with the host firewall. After editing or removing `ports:`, run `docker compose up -d` in the Compose directory to recreate the container with the updated binding.

ArcReel does not validate the HTTP `Host` header. Restrict accepted hostnames on your reverse proxy (for example with Nginx `server_name`). If you tighten `CORS_ORIGINS` from the default wildcard to an explicit allowlist, include the origins of any browser-based MCP clients you use.

## 3. Configure an HTTPS reverse proxy {#https-reverse-proxy}

Your reverse proxy must meet four requirements:

1. **Terminate TLS** and forward `X-Forwarded-Proto`, `X-Real-IP`, and `X-Forwarded-For`.
2. **Disable proxy buffering for API and SSE routes.** Agent chat streams and live project updates use Server-Sent Events. Buffering or gzipping `text/event-stream` stalls live updates.
3. **Allow large uploads and long timeouts.** Set the body limit to at least 2 GB and read/send timeouts to `3600s` for project ZIP imports, video uploads, and long sessions.
4. **Preserve upstream cache headers.** ArcReel sets `Cache-Control` per route (`immutable` for fingerprinted media and frontend assets, `no-store` for HTML entry points). Do not overwrite these headers with `expires` or `add_header Cache-Control`.

### Nginx example {#nginx-config}

:::warning

HTTPS encrypts traffic in transit, and ArcReel media routes are not gated by web login. Never expose these examples directly on a public `:443` listener without independent access control. Bind the proxy to a VPN or private network, or enforce proxy-layer authentication (such as Basic Auth, mTLS, or a Zero Trust gate).

:::

This configuration buffers read-only media routes so backend workers release connections early, while keeping buffering disabled for SSE and API routes.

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

### Caddy example {#caddy-config}

Caddy provisions and renews Let's Encrypt certificates automatically. Set `flush_interval -1` so SSE frames stream without buffering:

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

## 4. Use a VPN or secure tunnel {#vpn-and-tunnels}

If you do not want to open port `443` publicly, keep ArcReel bound to `127.0.0.1:1241` and connect over a private overlay:

- **Tailscale or WireGuard.** Join the server and your workstation to the same tailnet or VPN, then serve ArcReel over HTTPS with `tailscale serve` or an internal TLS proxy.
- **Cloudflare Tunnel.** Run `cloudflared` pointing to `http://127.0.0.1:1241` and enforce login with Cloudflare Access. Check that tunnel settings allow long-lived SSE connections and match the upload sizes you need for project ZIP imports.

## 5. Verify remote access {#verify-remote-setup}

1. From an external machine, request `http://<public-server-ip>:1241/health` and confirm the connection is refused or times out.
2. Request `https://arcreel.example.com/health` and confirm HTTP 200.
3. Sign in through the HTTPS URL in a browser, open a project, and send a short message to the Agent. Confirm tokens stream smoothly and stay connected past 60 seconds.
4. If you use remote `/mcp`, verify your external client can call `list_projects` using its `arc-` token.
