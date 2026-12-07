---
status: accepted
---

# 会话级回环 MCP 与可演进 OAuth 中继边界

内嵌 ArcReel Agent 不再使用进程内 Python SDK MCP，改为由服务端在仅监听 `127.0.0.1` 的回环入口暴露会话级 Streamable HTTP MCP（[session_mcp.py](../../server/session_mcp.py)），向全部多引擎驱动提供一致的 Agent 工具集。同时建立统一的三级第三方 MCP 服务注册表（`mcp_servers` 表），在 1.0.0-rc 一期实现跨引擎共享挂载，并为二期选择性 HTTP OAuth 反向中继预留平滑演进边界。

## 规则

- **回环鉴权与传输适配**：会话级 MCP 采用可吊销的 `Authorization: Bearer` 请求头鉴权（严禁将令牌放入 URL 路径，以复用既有日志脱敏），服务端按令牌绑定 `session_id`、当前项目与只读/读写角色作用域。原生支持 Streamable HTTP 的引擎直连回环地址；仅支持 stdio 的引擎经极薄桥接进程（[session_mcp_stdio_bridge.py](../../server/session_mcp_stdio_bridge.py)）转发；Pi 通过运行时扩展（[pi_extension.mjs](../../server/agent_runtime/pi_extension.mjs)）注入保留名 `arcreel` 并防本地同名覆盖。
- **三级 MCP 注册表与密钥库**：[mcp_servers](../../lib/db/models/mcp_server.py) 支持「实例级 → 项目级 → 会话级」三层解析覆盖（[resolve_effective_mcp_servers](../../lib/mcp_registry/models.py)），支持 `stdio` 与 `http` 传输及可选 OAuth 客户端元数据。敏感环境变量、请求头与客户端密钥统一存入服务端加密密钥库（[SecretStore](../../lib/infra/secret_store.py)）或经 `${ENV_VAR}` 展开，配置中不存明文。支持只读发现并一键导入本机主流 CLI（Claude Code、Codex、Antigravity）已有 MCP 配置（[discovery.py](../../lib/mcp_registry/discovery.py)），导入时剥离硬编码密钥且绝不回写外部 CLI 配置文件。
- **一期直接注入边界与二期中继演进**：
  - **一期（1.0.0-rc）**：会话启动时按各引擎原生方式直接注入内置 `arcreel` 与启用的第三方 MCP 服务；`role="review"` 只读评审子会话不挂载任何第三方 MCP 服务。第三方 stdio MCP 经 [mcp_stdio_launcher.py](../../server/mcp_stdio_launcher.py) 启动，剥离 `ARCREEL_API_TOKEN` 与全部媒体供应商密钥。本阶段明确接受一项可见性边界：启用的第三方 MCP 凭据对其所属会话的 CLI 进程环境可见，且同操作系统用户下的第三方 stdio 子进程无独立内核文件隔离。
  - **二期预留**：注册表模型与会话 Bearer 鉴权已预留 [build_relay_mcp_url](../../lib/mcp_registry/models.py)，后续可按服务选择性启用服务端 HTTP OAuth 反向中继，将上游 OAuth 令牌与第三方凭据完全保留在服务端而不暴露给引擎进程，无需推翻数据模型或引擎驱动契约。

## Considered Options

- **继续使用进程内 Python SDK MCP**：否决。跨进程 CLI 引擎（Codex、Pi、ACP）无法调用进程内 Python 回调。
- **一期即实现全量单入口 MCP 聚合代理与 OAuth 反向中继网关**：否决。会显著拉长 1.0.0-rc 交付周期；一期先落地统一注册表、加密密钥库与中继地址约定，二期按需开启中继可平滑过渡。

## Consequences

- 内嵌会话与外部 `/mcp`（见 [ADR 0065](0065-remote-mcp-trusts-existing-api-keys.md)）消费同一份单源工具声明（见 [ADR 0087](0087-agent-toolset-single-declaration.md)），行为与错误码天然同源。
- 第三方 MCP 凭据与 ArcReel 内部管理凭证、媒体供应商密钥在启动器层面严格分离；完整隔离第三方 MCP 凭据对引擎进程环境的可见性依赖二期回环中继。
