---
status: accepted
---

# Agent 会话运行时职责划分、流生命周期与停机退出

[SessionManager](../../server/agent_runtime/session_manager.py) 持有活跃会话生命周期与内存池状态，其余横切职责按清晰边界拆分为独立模块：

- **[AgentEngineDriver](../../server/agent_runtime/driver.py) 与各引擎驱动（`server/agent_runtime/drivers/`）**：封装 Claude Code、Codex、Pi 与共享 ACP 的进程拉起、协议编解码、权限参数映射与能力声明；测试通过 `FakeEngineDriver` 覆盖顶层不变量。
- **[process_env.py](../../server/agent_runtime/process_env.py) 与 [cli_manager.py](../../server/agent_runtime/cli_manager.py)**：负责隔离的子进程环境组装、CLI 三层路径解析、托管发行版安装/更新租约与显式路径 `realpath` 守卫。
- **[session_mcp.py](../../server/session_mcp.py) 与 [wakeup_delivery.py](../../server/agent_runtime/wakeup_delivery.py)**：分别负责会话级回环 MCP 令牌生命周期（含 `role="review"` 只读子集）与异步批次/托管编排的持久化唤醒对账。
- **[SseChannel](../../server/sse_channel.py)**：负责订阅、广播、空闲唤醒和背压。初始快照与会话日志补读由各消费方负责。会话流传递订阅屏障、实时消息和心跳，内部溢出信号由流组件消化。

会话串行化与唤醒互斥见 [ADR 0028](0028-session-actor-single-task-serialization.md)，进程环境密钥隔离见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md)，多引擎驱动与接入抽象见 [ADR 0135](0135-multi-agent-engine-runtime-and-connection-abstraction.md)。

## 订阅生命周期

调用方通过 `async with` 消费会话和项目事件流，由上下文管理器负责订阅和退出注销。裸异步生成器在调用方提前跳出循环时不会自动关闭。断线取消可能发生在发送阶段，无法传入等待下一事件的迭代链，因此消费方在空闲唤醒时检查断线并正常退出循环。

会话流先交付订阅已建立的屏障，调用方随后读[持久事件日志](0048-session-event-log-single-ui-read-source.md)，并用序号过滤与实时消息重叠的条目。项目事件流先交付初始快照。任一流的订阅者追不上事件时，服务端结束对应流，由客户端重连补齐。

服务收到停机信号（`SIGTERM` / `SIGINT`）时，应用侧置位持久停机状态，向全部活跃的 `SseChannel` 订阅者发出结束信号，并在订阅注册点与流启动前等待阶段响应停机退出，使项目事件流与 Agent 会话流主动正常结束，避免浏览器长连接阻塞 Uvicorn 的 HTTP 连接排空。信号串联同时保留对 Uvicorn 服务退出状态的探测兼容，不破坏远程 MCP 流式连接的关停机制。客户端按既有的指数退避重连，在新实例就绪后经初始快照或 `Last-Event-ID` 恢复同步。

## 会话内存管理与停机退出

运行期间，`SessionManager` 通过并发会话上限淘汰（默认 5 个常驻会话）、单会话空闲延时回收（默认 5 分钟）与后台定期巡检控制常驻 CLI 子进程的内存占用；容量耗尽时拒绝新建而非强行终止在途轮次或子任务。

应用关停时，`assistant_service.shutdown()` 在关闭数据库之前执行，并与 `GenerationWorker.stop()` 并行等待，同时等待所有先前已启动的会话淘汰流程结束，避免两条独立清理路径串联挤压容器停机宽限期，或有淘汰任务在关库之后继续写库。每次淘汰或停机断开会话前，均先取消该会话挂起的澄清提问与权限审批等待，避免交互等待阻塞退出流程，并吊销该会话的回环 MCP 令牌。对于仍在运行中的会话，断连阶段为中断请求限定短预算，超时后按驱动协议执行有界进程终止。
