---
paths:
  - "server/agent_runtime/**"
  - "server/agent_toolset/**"
  - "lib/agent/**"
  - "agent_runtime_profile/**"
  - "tests/unit/server/agent_runtime/**"
  - "tests/integration/server/agent_runtime/**"
  - "tests/unit/lib/agent/**"
  - "tests/integration/lib/agent/**"
---

# Agent Runtime 与配置

按改动分支先读对应契约：

- **引擎能力与权限**：[AgentEngineDriver](../../server/agent_runtime/driver.py)、[ADR 0017](../../docs/adr/0017-engine-and-session-binding.md)、[ADR 0019](../../docs/adr/0019-tool-risk-and-authorization.md)。
- **事件流、分支与跨引擎切换**（UI 仅读 `agent_session_event_log`，分支按 `supports_native_fork`，跨引擎拒收 `agent_cross_engine_switch_unsupported`）：[ADR 0018](../../docs/adr/0018-conversation-delivery.md)。
- **会话串行、回环 MCP 与异步唤醒**（单源工具集、长任务异步返回批次句柄并经 `agent_wakeup_deliveries` 唤醒）：[Agent Runtime](../../website/docs/dev/architecture.md#agent-runtime)、[ADR 0018](../../docs/adr/0018-conversation-delivery.md)、[ADR 0027](../../docs/adr/0027-agent-host-trust.md)。
- **内嵌技能投影与双作用域记忆**（`.agents/skills/` 与 `AGENTS.md` 单源三方同步；纯 Markdown Wiki + `agent_memory_search_docs`）：[ADR 0020](../../docs/adr/0020-portable-agent-context.md)。
- **密钥隔离与信任边界**：[安全与信任边界](../../website/docs/dev/architecture.md#sandbox-and-security)、[ADR 0017](../../docs/adr/0017-engine-and-session-binding.md)、[ADR 0027](../../docs/adr/0027-agent-host-trust.md)、[ADR 0001](../../docs/adr/0001-project-write-boundary.md)。
