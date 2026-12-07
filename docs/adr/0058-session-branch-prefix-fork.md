---
status: accepted
---

# 会话分叉按引擎能力分流，跨引擎恢复显式拒收

消息改写与分支会话不得原地删改历史，以免破坏 [会话事件日志](0048-session-event-log-single-ui-read-source.md) 的追加与续传语义。多引擎架构下，不同引擎对原生会话分叉的能力存在客观差异，因此按驱动声明的 `EngineCapabilities.supports_native_fork` 严格分流，不为不支持的引擎伪造精确前缀分叉：

- **支持原生分叉的引擎（`supports_native_fork=True`，如 Claude Code）**：消息改写从指定历史主线用户消息前的锚点创建分支会话，排除存在未决提问/审批或会切断工具调用与回执配对的位置；新会话继承原引擎与绑定接入，保留原会话与替换指针，删除分支时可接续至后继。校验与发布由 [event_log.py](../../server/agent_runtime/event_log.py) 与 [session_branch.py](../../server/agent_runtime/session_branch.py) 承担。
- **不支持原生分叉的引擎（`supports_native_fork=False`，如 Codex、Pi 与共享 ACP）**：前端隐藏精确消息改写，改由显式入口 `POST /api/v1/projects/{project_name}/assistant/sessions/{session_id}/branch-from-summary` 提供「基于事件日志摘要新开分支」。`anchor_entry_uuid` 为可选参数：工作台默认不传锚点，此时 `_start_summary_branch` 从整个事件日志中选取最后 20 条主线用户/助手文本条目；仅在传入锚点时才截取该锚点之前的条目。每条文本最多保留 400 字符并跳过工具结果与子智能体条目（并非全文摘要），作为新会话起始上下文，并在界面明确标注其为摘要分支而非原生精确前缀复刻。
- **跨引擎冷恢复与中途切换显式拒收**：1.0.0-rc 不支持同会话中途切换底层智能体引擎或跨引擎冷恢复。当请求的配置切换或恢复会导致 `engine_kind` 变更时，服务端统一以 `agent_cross_engine_switch_unsupported` 明确拒收并引导新建会话；同时在会话元数据 `(engine_kind, connection_id, engine_thread_id, account_ref)` 上保留扩展位供后续版本演进。

## Considered Options

- **为 Codex / Pi / ACP 伪造「无损精确消息改写」**：否决。这些引擎不暴露可重建精确内部 KV/工具状态的前缀分叉接口，伪造改写会误导创作者以为底层上下文完全一致。
- **原地删除事件日志尾部并复用原会话**：否决。会破坏 SSE cursor 续传、多标签页投影与历史分支可追溯性。

## Consequences

- 分支父会话、锚点与替换指针独立持久化；改写或新开摘要分支只改变后续对话上下文，已发生的文件写入、生成任务与费用记录继续有效。
- 历史 `legacy_sdk` 归档会话仅支持只读回看，不支持继续发送或原生改写。
