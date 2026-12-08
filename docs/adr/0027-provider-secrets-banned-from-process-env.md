---
status: accepted
---

# 供应商密钥按调用注入并限制子进程继承

供应商密钥存于应用的凭证存储。全局环境既会向子进程传播，也无法表达会话间不同的生效凭证。保护分三层：

1. **服务启动期 fail-fast**：服务启动时拒绝父进程环境中已知的供应商密钥（由 `server.app.assert_no_provider_secrets_in_environ()` 执行）。清单见 [环境变量约定](../../lib/config/env_keys.py)。
2. **会话子进程受控环境注入**：多引擎驱动在启动会话子进程时，通过 [process_env.py](../../server/agent_runtime/process_env.py) 构建隔离的子进程环境，仅注入本会话所绑定来源所需的单一凭证（统一供应商下该会话绑定凭证的 API 密钥与协议地址，或官方 OAuth 所需的受控状态目录），其余全部已知供应商密钥与敏感变量一律清除，绝不写入全局 `os.environ`，也不改写用户本机 CLI 配置文件。
3. **第三方 MCP 子进程隔离**：用户登记的第三方 stdio MCP 服务由 [mcp_stdio_launcher.py](../../server/mcp_stdio_launcher.py) 启动，显式剥离 `ARCREEL_API_TOKEN` 与全部媒体供应商密钥，确保第三方 MCP 子进程无法继承 ArcReel 内部管理凭证或媒体供应商密钥（见 [ADR 0136](0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）。

内嵌智能体会话仍按需保留用于 ArcReel HTTP API 的短期凭证 `ARCREEL_API_TOKEN`，其权限与信任边界见 [ADR 0069](0069-embedded-agent-http-api-access.md)。

## 智能体会话凭证来源

ArcReel Agent 会话支持两类凭证来源（见 [ADR 0135](0135-multi-agent-engine-runtime-and-connection-abstraction.md) 与 [ADR 0138](0138-unified-api-provider-system-and-dual-plane-billing.md)）：一是直接引用统一供应商（内置或自定义）下已启用的文本模型及其绑定凭证；二是独立管理的智能体接入（官方订阅 OAuth 登录与自定义本地 ACP）。每次启动或重连会话时，会话运行时从数据库读取该会话持久化的来源绑定，按所选引擎驱动注入会话子进程环境或临时配置。切换供应商生效凭证或实例默认配置只影响后续新会话，已运行或历史会话继续使用各自绑定的凭证与计费口径，见 [ADR 0102](0102-agent-cost-computed-per-request-from-tokens.md) 与 [ADR 0133](0133-agent-session-config-and-credential-isolation.md)。
