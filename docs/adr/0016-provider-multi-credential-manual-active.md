---
status: accepted
---

# 每个内置供应商使用一套生效凭证

凭证有自己的名称、密钥、地址和生效状态。内置供应商可保存多套凭证，由用户手动切换全局生效的一套。删除生效凭证时自动选用最早创建的剩余凭证。凭证及生效状态存于独立表，用事务和唯一约束保证每个供应商至多一套生效凭证，切换后使通道缓存失效。

专表避免共享键值配置的命名约定和单个 JSON 值的并发读改写。手动切换让当前使用哪套密钥可预测。智能体接入独立管理，隔离边界见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 与 [ADR 0135](0135-multi-agent-engine-runtime-and-connection-abstraction.md)。
