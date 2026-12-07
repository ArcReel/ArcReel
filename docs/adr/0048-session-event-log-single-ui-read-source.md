---
status: accepted
---

# 会话事件日志：ArcReel 自主会话身份与 UI 时间线唯一读源

如果 Agent 对话的 UI 真相分散在底层引擎私有存储、内存 buffer 与流式预览中且缺乏共享身份，多引擎接入与断线重连的一致性就只能靠启发式拼接。决定由 ArcReel 持有自主 `session_id` 主身份，并以**会话事件日志**（按会话维护单调递增 `seq` 的独立持久化表）作为 UI 时间线与历史回看唯一读源；1.0.0-rc 彻底移除原 Claude SDK transcript 数据库镜像（原 ADR 0029）。

- **条目在写入点定型**：工具调用、任务唤醒通知、中断、skill 调用、澄清提问、权限审批与托管子会话（`delegate_task`）归属等语义只在入日志一处定型并持久化；skill 条目只记名与入参，注入全文不进日志。
- **用户消息身份与排队接纳**：POST 由服务端分配消息 UUID，在支持排队的引擎上先作为服务端内存态排队消息下发，待驱动报告接纳后写入日志并分配 `seq`；新会话首条消息在初始化时写入 `seq 0`。前端不渲染本地合成消息，重试靠请求侧幂等键。
- **SSE 推送与增量投影**：持久化到事件日志的 `entry` 事件以 `seq` 作为 SSE `id` 字段，断线后可按 cursor 续传；非日志临时事件（如 `status` 事件及 `stream_startup_failure_events` 推送的启动失败 `entry`）不写入事件日志且不带 `seq`/`id`，不可按 cursor 重放。流的生命周期跟随会话而非单轮对话；turn 结构组装（合并连续 assistant、回填 tool_result、就地更新 task）由前端投影层（[entry-projection.ts](../../frontend/src/utils/entry-projection.ts)）完成。增量投影器与全量入口共用同一实现，依托「按 `seq` 升序、同 `seq` 条目不可变、集合只增不减」的日志契约，仅比较旧前缀首尾端点引用即可增量折叠新增后缀。
- **前端取消域拆分**：在 Agent 会话 hook（[useAssistantSession.ts](../../frontend/src/hooks/useAssistantSession.ts)）中，项目级读取绑定 `projectAbortRef`，会话自动选择与切换加载绑定独立的 `loadAbortRef`，防止会话切换误伤项目级读取或迟到冷读覆写新选中会话。
- **流式预览（draft）与子时间线**：流式预览为服务端内存态，消息完成时被同 `message_id` 的日志条目精确替换；托管子会话与原生子智能体消息全量收录为带 `parent_tool_use_id` 的条目，前端按父调用归组为可折叠子时间线卡片。
- **会话身份绑定与历史归档**：每个会话持久化 `(engine_kind, connection_id, engine_thread_id, account_ref)`，底层引擎自身状态目录仅承担该引擎的原生冷恢复上下文，不作为 UI 读源。1.0.0-rc 升级迁移在删除旧 SDK transcript 表前逐会话完成并校验 `agent_session_event_log` 回填（见 [legacy_transcript_backfill.py](../../lib/agent/legacy_transcript_backfill.py)），历史旧版会话标记为 `legacy_sdk` 只读归档展示。

## Considered Options

- **保留 SDK JSONL transcript 数据库镜像双写（原 ADR 0029）**：否决。该镜像强绑定单一 Claude SDK 私有格式，无法复用到 Codex、Pi 与 ACP；升级迁移前逐会话完成事件日志回填并校验通过后即以只读归档保留，回填校验失败（例如数据库记录与本地 transcript 分支不一致）的会话保留原记录并标记 `backfill_failed_needs_review` 待人工排查，不静默清空。注意若旧本地 JSONL 仅存于未继续提供的自定义 `CLAUDE_CONFIG_DIR` 且会话缺少带 `firstPrompt` 的摘要，回填会将空来源标为 `migrated_readonly` 而非待检查，因此升级前须按[1.0.0-rc 升级迁移指南](../../website/docs/guide/upgrade-1.0.md#before-upgrade)保留并挂载原配置目录。
- **POST 时即写日志或直接以引擎本地存储为 UI 读源**：否决。前者在排队/自主唤醒并发时会导致时序错位，后者会让多引擎前端渲染割裂。

## Consequences

- 新增 UI 事件类型必须在写入点定型；渲染端与读取端不做语义嗅探、不做内容去重。
- 跨引擎不支持原生分叉时，[基于事件日志摘要的新开分支](0058-session-branch-prefix-fork.md) 直接以会话事件日志为摘要来源。
- 增量投影依赖调用方遵守按 `seq` 升序、同 `seq` 条目不可变、集合只增不减的契约；展示层不得原地改写投影器累积态。
