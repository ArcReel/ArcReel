---
status: accepted
---

# 会话执行串行化、能力门控与持久化唤醒调度

多智能体引擎驱动（Claude Code、Codex、Pi、ACP）的底层子进程均不支持对同一会话并发下发消息、中断或配置重连；同时，异步批量生成与 `delegate_task(mode="async")` 会在无新用户消息时触发服务端自主唤醒。决定以每会话串行锁（[keyed_locks.py](../../server/agent_runtime/keyed_locks.py)）与独占会话句柄的生命周期协调来串行化全部会话操作：

- **驱动能力矩阵门控**：每个引擎通过 [EngineCapabilities](../../server/agent_runtime/driver.py) 声明是否支持运行中排队输入、排队消息撤回、中断、冷恢复、原生分叉及流式用量口径。对支持内置消息队列的引擎，用户消息按引擎接纳信号（`started` / `cancelled`）转入事件日志；对不支持运行中并发排队或撤回的引擎，会话服务按能力矩阵显式门控，不伪造未支持的调度语义。
- **准入锁与中断锁分级**：用户发送、消息改写、空闲配置切换、排队消息立即发送与服务端完成唤醒共用会话级准入锁 `_admission_locks`（[keyed_locks.py](../../server/agent_runtime/keyed_locks.py)），保证准入与状态变更互斥；公开中断入口不获取 `_admission_locks`，而是直接委托 `SessionManager.interrupt_session()` 获取会话句柄锁 `managed.send_lock` 协调当前活跃轮次。改写路径在持有 `_admission_locks` 后调用内部中断获取 `managed.send_lock`；立即发送路径（`send_queued_message_now`）在持有 `_admission_locks` 下先撤回排队消息，再直接获取 `managed.send_lock` 并以 `priority="now"` 重新发送，不经过内部中断。两条路径均遵守 `_admission_locks` → `managed.send_lock` 的固定锁序，避免在中断路径重复获取准入锁导致自锁。
- **生成批次提交完成态与持久化唤醒投递**：
  - 生成批次持久化 `submission_state`（`submitting` → `submitted`），仅当全部成员入队并落为 `submitted` 后才允许执行终态判定与唤醒；提交落定瞬间主动执行一次终态评估，兜底空批次或全员受阻批次。
  - 持久化 per-session 的唤醒投递表 `agent_wakeup_deliveries`（`pending` → `dispatched` → `acknowledged` / `suppressed`，见 [wakeup_delivery.py](../../server/agent_runtime/wakeup_delivery.py)）。对已删除、已被分支取代或原接入已删除的会话标记 `suppressed` 抑制自主唤醒；服务启动与会话恢复时对账未消费终态投递；若崩于派发之后且底层引擎无法确认接收状态，仅在会话层呈现终态结果，绝不自动重放付费生成工具调用。

## Considered Options

- **继续直接依赖单一 Claude SDK 的私有控制帧与内存态排队（旧做法）**：否决。Codex、Pi 与 ACP 均无对应的私有 SDK 协议帧，且内存态唤醒在服务重启后丢失终态通知。
- **由调用方各自加锁或允许唤醒与用户发送并发竞争**：否决。会导致配置切换、分叉取代与自主唤醒之间出现竞态甚至重复触发生成任务。

## Consequences

- 任何新增的会话写操作（发送、改写、切换配置、唤醒投递、断开淘汰）必须先获取该会话的串行锁。
- 异步生成与 `delegate_task(mode="async")` 复用同一套持久化 `wakeup_delivery` 状态机，确保重启可对账且不重放付费调用。
