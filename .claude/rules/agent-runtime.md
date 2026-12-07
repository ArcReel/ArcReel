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
  - "pyproject.toml"
  - "uv.lock"
---

# Agent Runtime 与 Agent 配置

ArcReel 1.0.0-rc 采用统一的多智能体引擎运行时（[AgentEngineDriver](../../server/agent_runtime/driver.py)），覆盖 Claude Code、Codex、Pi 与共享 ACP（含 Antigravity 与自定义本地 ACP）。修改驱动、会话、回环 MCP、唤醒投递、权限或事件日志时，严格遵守以下契约：

- **能力矩阵与权限门控**：驱动通过 `EngineCapabilities` 显式声明能力，会话服务与前端按能力启停交互；引擎不支持 `approval-required` 时 fail-closed 拒启动。详见 [ADR 0135](../../docs/adr/0135-multi-agent-engine-runtime-and-connection-abstraction.md)。
- **事件日志唯一读源**：UI 时间线与历史回看仅读 `agent_session_event_log`（见 [ADR 0048](../../docs/adr/0048-session-event-log-single-ui-read-source.md)）；分支按 `supports_native_fork` 分流，跨引擎切换以 `agent_cross_engine_switch_unsupported` 拒收（见 [ADR 0058](../../docs/adr/0058-session-branch-prefix-fork.md)）。
- **回环 MCP 与统一异步契约**：内嵌会话通过仅监听 `127.0.0.1` 的回环 Streamable HTTP MCP（`Authorization: Bearer` 头鉴权）消费单源工具集；长任务一律异步提交并返回 `generation_batch` 句柄，由持久化唤醒投递表 `agent_wakeup_deliveries` 驱动自主唤醒（见 [ADR 0028](../../docs/adr/0028-session-actor-single-task-serialization.md)、[ADR 0087](../../docs/adr/0087-agent-toolset-single-declaration.md)、[ADR 0136](../../docs/adr/0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）。
- **技能投影与双作用域记忆**：项目技能与指令以 `.agents/skills/` 与 `AGENTS.md` 为单一真相源（见 [ADR 0128](../../docs/adr/0128-project-agent-profile-three-way-sync.md)），项目/用户记忆采用纯 Markdown 双作用域 LLM Wiki 模型与可移植 `agent_memory_search_docs` 检索（见 [ADR 0137](../../docs/adr/0137-dual-scope-llm-wiki-agent-memory.md)）。

修改 Agent 工具、会话操作或内嵌配置时，先阅读 [Agent Runtime](../../website/docs/dev/architecture.md#agent-runtime)。修改密钥隔离或信任边界时，先阅读 [安全与信任边界](../../website/docs/dev/architecture.md#sandbox-and-security) 与 [ADR 0003](../../docs/adr/0003-agent-project-json-edits-via-tools.md)。
