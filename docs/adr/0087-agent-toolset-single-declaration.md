---
status: accepted
---

# Agent 工具集单源声明与统一异步批次契约

Agent 工具集中的每个工具只维护一份宿主无关的声明，包含名称、完整中文描述（参数说明写在请求模型字段上）、由 pydantic 请求模型派生的 schema、迁移阻断策略（必填，不设默认）、domain key 与 handler（`server/agent_toolset/`）。内嵌会话级回环 MCP（见 [ADR 0136](0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）与外部 `/mcp`（见 [ADR 0065](0065-remote-mcp-trusts-existing-api-keys.md)）两个宿主各持一个薄 adapter，只把这份声明投影成各自的注册形式与结果信封。

1.0.0-rc 消除了原两宿主在长任务上的「内嵌同步阻塞 vs 外部异步句柄」割裂，两宿主之间唯一允许的协议差异收敛为一轴——**项目如何确定**（仅对作用于既有项目的工具：内嵌会话由回环 MCP 令牌绑定的会话上下文决定、schema 不暴露 `project`；外部 `/mcp` 每次显式指定。`list_projects`、`create_project`、全局资产库查询与 5 个用户记忆工具没有目标项目，两宿主都不带 `project`）。

## 统一异步长任务契约

- **双宿主一律非阻塞提交**：所有 `long_task=True` 生成类工具在内嵌会话与外部 `/mcp` 上均创建持久化生成批次后立即返回 `generation_batch` 句柄，彻底消除跨进程 CLI 客户端因长阻塞引发的工具调用超时。预览、试跑预检与参数/准入拒绝保持同步即时返回，不创建批次。
- **按操作类型强类型化的 `terminal_payload`**：外部 `/mcp` 轮询批次查询与内嵌会话完成唤醒消费完全一致的按 `operation` 强类型化 `terminal_payload`（正确保留剧本编写 `partial` 状态、分集规划游标与耗尽标志、成片版本化下载链接等）。
- **内嵌服务端自动唤醒**：内嵌会话提交批次时持久化 `(origin_session_id, tool_call_id, batch_id)`、批次 `submission_state`（`submitting` → `submitted`）与 per-session `wakeup_delivery` 投递记录；全部任务终结后由服务端以自主轮次唤醒对应会话并交付 `terminal_payload`（见 [ADR 0028](0028-session-actor-single-task-serialization.md)）。
- **其余一律同源**：adapter 不改写 problem code、不另起 domain key、不增删结果字段；同一个 `ToolOutcome` 在两宿主编码出相同的 JSON。

## Considered Options

- **保留「内嵌同步等待终态、外部返回批次句柄」双轴差异（旧做法）**：否决。多引擎架构下，内嵌会话改为跨进程回环 MCP，持续数分钟的同步工具阻塞会直接触发 Codex、Pi、ACP 等客户端的 MCP 调用超时，也会阻碍用户在生成期间插话或取消排队任务。
- **按宿主分别维护工具声明或手写 `MIGRATION_BLOCKED_TOOL_IDS` 集合**：否决。每处宿主专属维护都会造成错误码、结果字段与迁移门禁漂移；把迁移阻断策略设为声明必填字段才能落实 [ADR 0062](0062-artifact-lifecycle-and-currency.md)。

## Consequences

- 领域行为在 handler（`ToolOutcome`）层测一次；adapter 仅由按声明表驱动的双宿主一致性测试、信封测试与统一 `terminal_payload` 契约测试守护。
- `ARCREEL_MCP_TOOL_IDS` 与迁移阻断集合均由声明派生，迁移拒绝说明由策略自动拼接到最终工具描述末尾。
- 内嵌会话在回环 MCP 额外暴露单层托管编排工具 `delegate_task`（见 [ADR 0134](0134-agent-capability-boundary-and-four-layer-harness.md)），不暴露给外部 `/mcp`。
