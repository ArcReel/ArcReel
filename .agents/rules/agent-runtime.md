---
trigger: glob
globs: "server/agent_runtime/**, server/agent_toolset/**, lib/agent/**, agent_runtime_profile/**, tests/unit/server/agent_runtime/**, tests/integration/server/agent_runtime/**, tests/unit/lib/agent/**, tests/integration/lib/agent/**"
paths: "server/agent_runtime/**, server/agent_toolset/**, lib/agent/**, agent_runtime_profile/**, tests/unit/server/agent_runtime/**, tests/integration/server/agent_runtime/**, tests/unit/lib/agent/**, tests/integration/lib/agent/**"
---

# Agent Runtime 与配置

引擎能力以 [AgentEngineDriver](../../server/agent_runtime/driver.py) 为准。修改前先核对涉及的契约。

- [会话绑定与引擎切换](../../docs/adr/0017-engine-and-session-binding.md)、[事件投递与分支](../../docs/adr/0018-conversation-delivery.md)、[回环 MCP 与异步唤醒](../../website/docs/dev/architecture.md#agent-runtime)
- [工具授权](../../docs/adr/0019-tool-risk-and-authorization.md)、[项目写入边界](../../docs/adr/0001-project-write-boundary.md)、[宿主与凭证隔离](../../docs/adr/0027-agent-host-trust.md)、[访问控制与信任边界](../../website/docs/dev/architecture.md#sandbox-and-security)
- [内嵌技能与记忆](../../docs/adr/0020-portable-agent-context.md)
