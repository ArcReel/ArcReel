---
status: accepted
---

# ArcReel Agent 会话级来源、模型、权限绑定与隔离

ArcReel Agent 支持在同一项目下并发运行绑定不同模型来源的会话——既可以是统一供应商（内置或自定义）下的文本模型及具体凭证，也可以是独立直连的智能体接入（OAuth 订阅登录或自定义本地 ACP）——并在对话输入栏直接选择或切换来源、主对话模型、单一「推理强度（`reasoning_effort`）」与四级权限模式，同时保持多会话在认证、账号身份、协议路由与双平面计费上的完全隔离。会话元数据（`agent_sessions`）持久化带类型的来源绑定与运行状态，不再通过修改供应商生效凭证或实例默认配置来实现对话内切换。

## 规则

- **带类型来源绑定随会话持久化**：会话创建时解析一次并持久化明确来源，冷启动与重连均按会话持久化记录装配，不回退到当前生效凭证或实例默认配置：
  - **统一供应商模型来源**：持久化 `provider_id`、`model`、凭证引用（内置 `provider_credential.id` 或自定义供应商行 ID）、已解析的线协议 `wire_protocol` 与生效引擎 `engine_kind`（以及关联原生 CLI 状态目录的不透明命名空间，防止迁移或合并时冲突）。
  - **智能体直连来源（OAuth / 本地 ACP）**：持久化 `connection_id`、`engine_kind`、`engine_thread_id` 与预期 `account_ref`（OAuth）。
  - 两类来源共用 `reasoning_effort`、`permission_mode` 与归档只读态字段。
- **跨引擎切换显式拒收与账号/凭证隔离**：同会话空闲切换仅允许在相同 `engine_kind` 内变更来源、模型、推理强度或权限模式；若目标来源对应的底层引擎与当前会话不同，服务端以 `agent_cross_engine_switch_unsupported` 明确拒收并引导新建会话（见 [ADR 0058](0058-session-branch-prefix-fork.md)）。冷恢复 OAuth 会话时按绑定直连的 `cli_path` / `state_dir` 探测当前认证态并核对 `account_ref`，账号变化时阻断静默串号。对于统一供应商会话：切换通道生效凭证 A→B 不影响已绑定 A 的既有会话；原地更新 A 的密钥/地址/计费模式（如过期轮换或切换计费模式）通过非敏感 `credential_fingerprint` 感知：向已有驻留会话发起普通发送、重发排队消息或后台自动唤醒时，会话空闲且引擎支持冷恢复则无缝以原 `engine_thread_id` 重建句柄并继续使用新凭证与计费快照；轮次运行中（含等待轮次内审批）则抛出 `SessionBusyError`——HTTP 发送与排队重发入口据此返回 HTTP 409（`agent_session_busy_credential_rotated`），后台自动唤醒则将其记为未确认投递、仅呈现终态结果并抑制重放（不返回 HTTP 409）；改写（在无排队消息与待回答提问时先中断旧轮次再分叉出新会话）与摘要分支（直接新建会话）均以新会话加载最新凭证，不经由旧驻留句柄的忙态拦截；未传入 `provider_id` 的非换源配置更新（仅改权限、推理强度或模型）强制启用 `strict_preserve_credential`，若绑定的凭证 A 已被删除（配合不可复用自增主键，见 [ADR 0016](0016-provider-multi-credential-manual-active.md)）绝不静默回退到通道新激活凭证，直接阻断下次发送、冷恢复、此类非换源修改与自动唤醒并提示重选；若请求显式传入 `provider_id`（如在选型器重选同供应商模型）且原凭证 A 已删除，则视为显式重新选源并解析至该通道当前生效凭证。
- **单一主模型与推理强度三态求值**：统一供应商会话仅绑定单一主模型，彻底取消 Claude 专属的 `haiku`/`sonnet`/`opus`/`subagent` 槽位（第三方 Claude 路由自动将子档位对齐主模型，Anthropic 官方与订阅直连沿用引擎自身默认路由）。推理强度规范档位为「默认（`None`）」及 `off`、`low`、`medium`、`high`、`xhigh`、`max`，按供应商模型的条目绑定与 [ADR 0105](0105-model-name-to-entry-matching.md) 查询目录三态 `reasoning_efforts`；切换至不支持当前显式强度的已知模型时重置为默认并回传重置标记。
- **空闲原子切换与失败保底**：仅在会话空闲且无排队消息、无待回答提问/审批时接受切换，与发送、改写、唤醒共用按会话串行锁（见 [ADR 0028](0028-session-actor-single-task-serialization.md)）。新配置重连成功后再落库并同步更新独立存储的「新会话默认配置」；重连失败保留旧持久化状态与用户输入草稿。
- **已删来源不级联置空**：会话对 `connection_id` 或供应商凭证的引用不设 `ON DELETE SET NULL`，以区分「尚未初始化的老会话」与「所引直连或凭证已被删除」；后者阻断发送与自动唤醒并引导重选。打开历史会话、新建分支会话或只读回看 `legacy_sdk` 归档均不回写新会话默认。

## Considered Options

- **切模型/凭证时直接修改供应商生效凭证或实例默认配置**：否决。多会话并发运行时会互相串账号、串密钥与串计费口径，违反 [ADR 0102](0102-agent-cost-computed-per-request-from-tokens.md)。
- **先落库新配置、延迟到下轮发送才重连**：否决。重连失败后旧配置与新会话默认已被覆盖，破坏原子切换语义。
- **原地改 Key 时递增修订号并作废既有会话**：否决。密钥过期轮换属于常规维护操作，强制作废全部历史会话会反向伤害体验（见 [ADR 0138](0138-unified-api-provider-system-and-dual-plane-billing.md)）。

## Consequences

- 同一实例可并发运行不同引擎（Claude Code、Codex、Pi、Antigravity / 自定义 ACP）、不同供应商凭证及不同计费模式（`metered` / `subscription`）的会话，彼此子进程环境、状态目录与账本记录互不干扰。
- 在供应商设置页切换通道生效凭证或在智能体页修改实例默认配置时，仅影响后续新会话，不改动已有会话绑定。
- 会话配置切换成功后经事件流广播 `session_config` 事件，供多标签页同步并刷新上下文窗口指标。
