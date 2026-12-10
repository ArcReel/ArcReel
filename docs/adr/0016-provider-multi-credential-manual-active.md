---
status: accepted
---

# 每个内置供应商通道使用一套生效凭证

凭证有自己的名称、密钥、地址、计费模式（`billing_mode`）和生效状态。内置供应商按独立通道（含同一厂商下的不同接入方案，见 [ADR 0138](0138-unified-api-provider-system-and-dual-plane-billing.md)）各自保存多套凭证，由用户手动切换该通道当前生效的一套；同一厂商的不同方案通道各自独立生效、互不顶替。删除生效凭证时自动选用最早创建的剩余凭证；凭证表启用不可复用自增主键（`sqlite_autoincrement`），且 SQLite 重建表迁移（`e5f3b9a8c412`、`f6a4c2d9e523`）显式保留 `sqlite_sequence` 高水位（含同步抬高 `asset_library_binding` 引用上限），避免删建后复用原 ID 导致既有 Agent 会话错绑。

专表避免共享键值配置的命名约定和单个 JSON 值的并发读改写。手动切换让新任务与新会话使用哪套密钥可预测，且不影响已绑定具体凭证的在途 Agent 会话（见 [ADR 0133](0133-agent-session-config-and-credential-isolation.md)）。非 API 供应商型的智能体直连（OAuth 订阅与本地 ACP）独立管理，隔离边界见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 与 [ADR 0135](0135-multi-agent-engine-runtime-and-connection-abstraction.md)。
