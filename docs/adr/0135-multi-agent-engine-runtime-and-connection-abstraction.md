---
status: accepted
---

# 多智能体引擎运行时与接入抽象

ArcReel 1.0.0 彻底移除单一的 Claude Agent SDK 运行时，将对话执行层收口为统一的 [AgentEngineDriver](../../server/agent_runtime/driver.py) 驱动契约，覆盖 Claude Code、Codex、Pi 与共享 ACP（含 Antigravity 与自定义本地 ACP）四类驱动，不再维护独立于引擎之外的 API 密钥直连栈，也不再在智能体侧维护平行于供应商体系的 API 密钥表（见 [ADR 0138](0138-unified-api-provider-system-and-dual-plane-billing.md)）。

## 规则

- **能力矩阵显式门控**：每个驱动声明 `EngineCapabilities`（支持的权限模式集合、输入接纳信号、排队消息撤回、中断、冷恢复、原生分叉 `supports_native_fork`、结构化提问与审批、用量上报口径及账号/状态目录身份）。会话服务与前端严格按能力矩阵启停交互，不为不支持的能力伪造语义。
- **两类来源与目录隔离**：
  - **智能体直连（`agent_connections`）**：仅保留 `oauth`（官方订阅 OAuth 登录：Claude Code、Codex、Antigravity）与 `local_acp`（自定义本地 ACP 命令）两种直连类型，彻底移除 `auth_mode="api_key"`。OAuth 严格委托各引擎官方未修改 CLI 流程，支持本机浏览器授权与远端自托管设备码 / 粘贴回调 URL，绝不逆向或代持上游私有 OAuth Client Secret；冷恢复时按绑定直连的 `cli_path` / `state_dir` 探测认证态并核对 `account_ref`，防止静默串号。容器部署按引擎挂载独立状态卷（`.claude`、`.codex`、`.gemini`、`.pi`）。界面主动展示订阅与本地 ACP 对应的智能体引擎类型。
  - **统一 API 供应商模型与四协议自动路由**：所有上游 API 密钥模型统一在「供应商」体系管理并直接供 Agent 选用，按所选文本模型的可用线协议自动路由承载引擎（Anthropic → Claude Code、OpenAI Responses → Codex、OpenAI Chat Completions / Gemini → Pi），默认隐藏底层引擎并仅在次级入口允许受支持引擎覆写。密钥与地址仅通过受控会话子进程环境或会话级临时配置注入，绝不写入全局进程环境或改写用户本机 CLI 配置文件。
- **四级有序权限模型与 fail-closed**：统一权限枚举为 `approval-required` < `auto-accept-edits` < `auto` < `full-access`（创作会话默认 `full-access`），由各驱动精确映射原生参数。引擎不支持目标档位时向更严格档位安全降级；若连 `approval-required` 都无法强制拦截，用户显式请求 `approval-required` 时拒绝启动。结构化澄清提问与权限模式正交，在 `full-access` 下仍保持可用。
- **三层 CLI 生命周期与显式路径守卫**：可执行文件解析顺序为「显式配置路径 > ArcReel 托管目录（`runtime/managed-cli`） > 登录 Shell PATH」。托管发行版采用版本化目录、校验和校验与活跃会话租约，升级不中断在途对话。显式 CLI 路径校验（[cli_lifecycle.py](../../lib/agent/cli_lifecycle.py)）对路径做 `realpath` 解析，拒绝指向任意项目目录或 `managed-cli` 之外数据目录的可执行文件，防止会话写入的文件被配置为可执行入口。

## Considered Options

- **继续保留 Claude Agent SDK 双栈兼容层**：否决。旧 SDK 绑定了 `PreToolUse`、内核沙箱强门禁与 JSONL transcript 镜像，保留双栈会长期拖累跨平台与多引擎演进；1.0.0 选择一次性安全迁移后彻底移除旧运行时。
- **为第三方 API 密钥维护独立于引擎驱动的直连对话循环**：否决。重复实现工具循环、流式中断与上下文管理会导致与 CLI 引擎行为分叉；统一经由引擎驱动执行可共享一套 MCP 注入、事件日志与权限模型。
- **在 `agent_connections` 中继续保留平行于普通供应商的 `api_key` 连接表与预设目录**：否决。四协议覆盖后与普通供应商高度重叠，导致重复配置密钥与单向拷贝债，故在 1.0.0 统一收口至通用供应商体系（见 [ADR 0138](0138-unified-api-provider-system-and-dual-plane-billing.md)）。

## Consequences

- Antigravity 复用共享 ACP 驱动（[acp.py](../../server/agent_runtime/drivers/acp.py)），按每会话进程参数注入动态 HTTP MCP 与无桌面登录能力，避免维护重复驱动。
- 历史旧版 SDK 会话在升级前完成事件日志回填并归档为 `legacy_sdk` 只读展示，不再继续对话。
