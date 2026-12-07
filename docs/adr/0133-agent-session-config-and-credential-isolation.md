---
status: accepted
---

# ArcReel Agent 会话级接入、模型、权限绑定与隔离

ArcReel Agent 支持在同一项目下并发运行绑定不同智能体接入（`agent_connection`）的会话，并在对话输入栏直接选择或切换接入、主对话模型、单一「推理强度（`reasoning_effort`）」与四级权限模式，同时保持多会话在认证、账号身份、路由绑定与双平面计费上的完全隔离。会话元数据（`agent_sessions`）持久化当前会话的 `engine_kind`、`connection_id`、`engine_thread_id`、`account_ref`、`model`、`reasoning_effort` 与 `permission_mode`，不再通过修改实例级默认接入来实现对话内切换。

## 规则

- **接入与计费随会话绑定**：会话冷启动与重连装配均按该会话持久化的 `connection_id` 读取引擎类型、认证模式（OAuth / 上游 API 密钥）、协议路由、条目绑定、`billing_mode` 与计价倍率，不回退到实例级默认接入。
- **跨引擎切换显式拒收与账号身份核验**：同会话空闲切换仅允许在相同 `engine_kind` 内变更连接、模型、推理强度或权限模式；若目标连接对应的底层引擎与当前会话不同，服务端以 `agent_cross_engine_switch_unsupported` 明确拒收并引导新建会话（见 [ADR 0058](0058-session-branch-prefix-fork.md)）。冷恢复 OAuth 会话时按绑定接入（`agent_connections`）的 `cli_path` / `state_dir` 探测当前认证态，在会话持久化有预期 `account_ref` 时核对是否一致，宿主机登录账号变化时阻断静默串号并提示重选。
- **单一推理强度映射与目录三态求值**：规范档位为「默认（`None`）」及 `off`、`low`、`medium`、`high`、`xhigh`、`max`，由各引擎驱动按原生协议映射。已知模型经条目绑定与 [ADR 0105](0105-model-name-to-entry-matching.md) 查询目录三态 `reasoning_efforts`；更换接入或模型（且未显式指定新的受支持强度）而目标模型的已知目录不支持当前显式推理强度时，推理强度重置为「默认（不传参）」、走重连路径并在响应中返回重置标记（`reasoning_effort_reset` / `reasoning_effort_reset_from`）；切换至能力未知模型时全展示全部档位、保留显式选择且不做本地拦截。
- **空闲原子切换与失败保底**：仅在会话空闲且无排队消息、无待回答提问/审批时接受切换，与发送、改写、唤醒共用按会话串行锁（见 [ADR 0028](0028-session-actor-single-task-serialization.md)）。新配置重连成功后再落库并同步更新独立存储的「新会话默认配置」；重连失败保留旧持久化状态与用户输入草稿。
- **历史与已删接入语义**：`agent_sessions.connection_id` 不设级联置空外键，以区分「尚未初始化的老会话」与「所引接入已被删除」；后者阻断发送与自动唤醒并引导重选。打开历史会话、新建分支会话或升级后只读回看 `legacy_sdk` 归档均不回写新会话默认。

## Considered Options

- **切接入时直接修改实例默认接入**：否决。多会话并发运行时会互相串账号、串密钥与串计费口径，违反 [ADR 0102](0102-agent-cost-computed-per-request-from-tokens.md)。
- **先落库新配置、延迟到下轮发送才重连**：否决。重连失败后旧配置与新会话默认已被覆盖，破坏原子切换语义。
- **`agent_sessions.connection_id` 设 `ON DELETE SET NULL`**：否决。删接入后会静默回退到其他接入，可能将上下文发送到用户未授权的服务。

## Consequences

- 同一实例可并发运行不同引擎（Claude Code、Codex、Pi、Antigravity / 自定义 ACP）及不同计费模式（`metered` / `subscription`）的会话，彼此子进程环境、状态目录与账本记录互不干扰。
- 在设置页切换实例级默认接入时，仅更新后续新会话默认，不改动已有会话的绑定。
- 会话配置切换成功后经事件流广播 `session_config` 事件，供多标签页同步并刷新上下文窗口指标。
