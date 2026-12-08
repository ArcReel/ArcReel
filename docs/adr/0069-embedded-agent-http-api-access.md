---
status: accepted
---

# 内嵌 Agent 以短期凭证调用 ArcReel HTTP API

内嵌创作 Agent 在低频自定义调用端点适配场景（`adapt-custom-endpoint`）需要读取供应商文档，并通过现有 HTTP API 验证、测试和保存调用端点。为这些低频系统配置复制一套常驻创作 MCP 工具会引入第二份接口面。

认证开启时，会话运行时通过 [process_env.py](../../server/agent_runtime/process_env.py) 为受控内嵌会话子进程签发 15 分钟有效且不续期的短期会话 JWT，通过 `ARCREEL_API_TOKEN` 与 `ARCREEL_API_BASE` 注入；认证关闭时 token 为空。长会话收到 401 后须重开会话获取新凭证。

为限制风险扩散，该短期会话凭证遵守两项明确边界：

- **禁止扩散至第三方 MCP 子进程**：[mcp_stdio_launcher.py](../../server/mcp_stdio_launcher.py) 强制剥离 `ARCREEL_API_TOKEN` 与媒体供应商密钥，绝不向用户自配的第三方 MCP 子进程传递（见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 与 [ADR 0136](0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）。
- **创作者专属管理与会话控制面路由拒收**：认证开启时，写入 MCP 服务注册表、CLI 状态探测与安装管理、智能体直连（OAuth / 本地 ACP）管理、OAuth 探测、账号额度查询、访问令牌管理、全部统一供应商与自定义供应商的变更/凭证/连通测试接口、系统文本试跑测试接口以及全部 `/assistant/*` 会话控制面与审批路由（`assistant.router` 全量挂载 `reject_embedded_agent`）均显式拒绝短期会话 JWT，防止会话进程改写自身或他人供应商密钥、持久化任意启动命令、签发长期通用访问令牌或借其他供应商凭据启动新会话/绕过审批。同时，托管子会话委派（`delegate_task`）中具备完整写权限的 `role="general"` 禁止跨源覆盖 `provider_id` 或 `connection_id`，且在存在父会话元数据时始终完整继承父来源（含双 ID 为空的宿主机直连），仅只读 `role="review"` 保留跨源审查能力。自定义调用端点适配链路（`/custom-endpoints/*` 的校验、预览、确认后试生成与保存）继续对内嵌 Agent 保持可用，以保障 `adapt-custom-endpoint` 的一条龙体验。

这一决策仍明确接受两项风险暴露：一是提示词注入可能导致短期 JWT 外泄，持有者可在有效期内调用允许的业务与端点配置 API；二是内嵌引擎进程可访问宿主机 loopback 服务（自托管信任边界见 [ADR 0003](0003-agent-project-json-edits-via-tools.md)）。轮换签名密钥可使已签发 JWT 提前失效，但会同时使所有网页登录态失效。计费或覆盖等操作前的创作确认属于 Agent 操作约束，不构成安全隔离。
