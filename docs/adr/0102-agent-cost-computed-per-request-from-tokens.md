---
status: accepted
---

# Agent 费用按归一化 token 自算，认证方式与双平面计费解耦

内嵌 Agent 的按量费用与媒体生成费用均以模型目录价目表为唯一单价真相源，但计费链路独立：内嵌 Agent 按归一化 token 用量乘以目录单价与智能体接入倍率算出参考费用，不采用底层 CLI 按内置价格表估算的费用数字；媒体生成费用按各模型目录声明的计量项（输出张数、参考图张数、视频时长、字符数，以及部分模型声明的 `video_tokens`、`image_output_tokens` 等 token 计量项）乘以供应商倍率与模型倍率之积计价，不套用智能体接入倍率与 Agent 归一化用量口径。同时，1.0.0-rc 将「认证方式（订阅登录 / 上游 API 密钥）」与「计费方式（`billing_mode`：`metered` 按量计费 / `subscription` 订阅包月）」显式解耦，形成清晰的双平面用量视图。

## 规则

- **计费模式显式声明与双平面隔离**：每条智能体接入（`agent_connection`）显式持有 `billing_mode`（`metered` / `subscription`）。现金参考花费汇总仅累加 `metered` 接入与媒体生成费用；`subscription` 接入（含官方 OAuth 订阅与包月 API 套餐，如 Coding Plan）绝不计入现金花费汇总，而是单独展示 token 用量、明确标注的 API 等价参考值，并在账号维度独立展示订阅额度窗口。
- **多引擎用量归一化与按轮记账**：各引擎驱动（Claude Code、Codex、Pi、ACP）上报的 token 用量与累计差分在入账前先经 [usage_extraction.py](../../server/agent_runtime/usage_extraction.py) 按统一口径归一化。每轮每个模型写一条供应商调用记录（`agent-<connection_id>`），按请求落上下文档并分别计价缓存读写；若底层驱动（如部分本地 ACP）本轮未返回用量，`TurnUsageMeter.close_turn()` 返回空列表，记账入口直接跳过入账而不填 0 伪装（缺少记录不代表实际消耗为零）。
- **倍率与条目绑定随会话冻结**：渠道价差仅用智能体接入倍率表达（默认 `1`），倍率、`billing_mode` 与条目绑定取会话启动/连接时绑定的 `agent_connection` 快照，不取记账时的实例默认接入（见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 与 [ADR 0133](0133-agent-session-config-and-credential-isolation.md)）。
- **未定价与历史兼容**：模型名对应不到模型条目时记为未定价（见 [ADR 0100](0100-price-table-meters-and-dimensions.md)）；底层 CLI 自报的 `costUSD` 不作为权威计费依据。升级迁移保留原有 `agent-<id>` 历史账单标签与已删接入显示语义。

## Considered Options

- **直接按认证方式推断是否计费（OAuth = 免费、API Key = 按量）**：否决。大量中转站与官方套餐（如 Coding Plan / Agent Plan）以 API 密钥形态提供包月额度，按认证方式硬绑会把包月套餐误算进现金花费。
- **采用 CLI 回报的 `total_cost_usd`**：否决。遇到非官方模型或第三方网关时会套用错误的内置价格，且各引擎上报口径不一致。

## Consequences

- 同一实例可同时运行订阅 OAuth、包月 API 套餐与按量 API 密钥接入，用量页清晰区分现金花费与套餐消耗，不误导创作者。
- 后台托管子会话（`delegate_task`）的用量按子会话所选智能体接入与 `billing_mode` 独立归账。
