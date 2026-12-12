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

- **引擎能力与权限**：[AgentEngineDriver](../../server/agent_runtime/driver.py)、[ADR 0135](../../docs/adr/0135-multi-agent-engine-runtime-and-connection-abstraction.md)、[ADR 0139](../../docs/adr/0139-tool-risk-and-engine-authorization.md)。
- **事件流、分支与跨引擎切换**（UI 仅读 `agent_session_event_log`，分支按 `supports_native_fork`，跨引擎拒收 `agent_cross_engine_switch_unsupported`）：[ADR 0048](../../docs/adr/0048-session-event-log-single-ui-read-source.md)、[ADR 0058](../../docs/adr/0058-session-branch-prefix-fork.md)。
- **会话串行、回环 MCP 与异步唤醒**（单源工具集、长任务异步返回批次句柄并经 `agent_wakeup_deliveries` 唤醒）：[Agent Runtime](../../website/docs/dev/architecture.md#agent-runtime)、[ADR 0028](../../docs/adr/0028-session-actor-single-task-serialization.md)、[ADR 0087](../../docs/adr/0087-agent-toolset-single-declaration.md)、[ADR 0136](../../docs/adr/0136-session-loopback-mcp-and-evolvable-relay-boundary.md)。
- **内嵌技能投影与双作用域记忆**（`.agents/skills/` 与 `AGENTS.md` 单源三方同步；纯 Markdown Wiki + `agent_memory_search_docs`）：[ADR 0128](../../docs/adr/0128-project-agent-profile-three-way-sync.md)、[ADR 0137](../../docs/adr/0137-dual-scope-llm-wiki-agent-memory.md)。
- **密钥隔离与信任边界**：[安全与信任边界](../../website/docs/dev/architecture.md#sandbox-and-security)、[ADR 0003](../../docs/adr/0003-project-writes-through-arcreel.md)。
