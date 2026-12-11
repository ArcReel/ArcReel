---
status: accepted
---

# 统一双平面计费与 Agent 按归一化 token 自算参考费用

内嵌 Agent 与媒体/文本生成均以模型目录价目表为唯一单价真相源，并共用统一供应商体系下的双平面计费口径（见 [ADR 0100](0100-price-table-meters-and-dimensions.md) 与 [ADR 0138](0138-unified-api-provider-system-and-dual-plane-billing.md)）：按量调用（`metered`）中，内嵌 Agent 按归一化 token 用量乘以目录单价与对应供应商/模型倍率算出参考费用（不采用底层 CLI 按内置价格表估算的费用数字），媒体与文本流水线按各模型目录声明的计量项（token、张数、时长、字符数等）乘以供应商倍率与模型倍率之积计价；订阅调用（`subscription`）现金列记 `NULL`，并按目录原价（固定倍率 `1`）推算 API 等价参考值。同时将「认证方式（OAuth 订阅 / 本地 ACP / API 密钥凭证）」与「计费方式（`billing_mode`：`metered` 按量计费 / `subscription` 订阅包月）」显式解耦，形成覆盖全站调用的双平面用量视图。

## 规则

- **计费模式上提至凭证与直连层**：内置供应商凭证、自定义供应商与智能体直连均显式持有 `billing_mode`（`metered` / `subscription`，其中官方 OAuth 订阅与本地 ACP 默认 `subscription` 且允许显式覆盖，套餐方案如 Agent Plan / Coding Plan 默认 `subscription`，取代原先靠 `multiplier=0` 归零的旧做法；自托管 ComfyUI 仍保留默认 `multiplier=0`）。现金参考花费汇总仅累加 `metered` 调用；`subscription` 调用（无论来自 Agent 还是媒体/文本流水线）现金列记 `NULL`、绝不计入现金汇总，而按目录价目表以固定倍率 `1` 写入估算的 `api_equivalent_cost` 并在套餐平面单独展示（已结算记录在使用记录表展示「套餐包含」，有可用估算时在第二行展示带约数标记的本币等价估算，套餐卡片按币种汇总并标明为估算值，实际以供应商账单为准）；账号级订阅额度窗口归属对应直连账号独立展示。
- **多引擎用量归一化与按轮记账**：各引擎驱动（Claude Code、Codex、Pi、ACP）上报的 token 用量与累计差分在入账前先经 [usage_extraction.py](../../server/agent_runtime/usage_extraction.py) 按统一口径归一化。每轮每个模型写一条供应商调用记录（统一供应商会话记录规范通道 `provider_id` + `purpose=assistant_session`，直连会话记录 `agent-<connection_id>`），按请求落上下文档并分别计价缓存读写；若底层驱动（如部分本地 ACP）本轮未返回用量，`TurnUsageMeter.close_turn()` 返回空列表，记账入口直接跳过入账而不填 0 伪装（缺少记录不代表实际消耗为零）。
- **定价与计费平面冻结**：Agent 会话在启动、冷恢复或切换配置时，从绑定的供应商模型凭证或直连快照 `billing_mode`、倍率与条目绑定，不取记账时的实例默认配置；其中统一供应商会话（`source_kind="provider"`）还在空闲重入时通过凭证指纹感知密钥、地址或 `billing_mode` 变更并重建支持冷恢复的句柄以刷新快照，而驻留中的统一供应商会话（凭证指纹未变时）以及驻留中的直连会话均沿用原快照，直连的 `billing_mode` 变更于下次冷恢复、重建或切换配置时生效（见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 与 [ADR 0133](0133-agent-session-config-and-credential-isolation.md)）；媒体与文本流水线在 `start_call` 创建 pending 调用时同步快照 `billing_mode` 与定价参数，确保完成、失败、中断恢复与试生成结算均保持原计费平面，不被中途切 Key 或删供应商改写。
- **未定价与历史兼容**：进入目录计价的按量调用（含成功的媒体/文本调用、携带实际用量的失败文本调用，以及已上报用量的 Agent 轮次含中断或失败轮次）在非零倍率乘积下模型名对应不到模型条目时记为未定价（按量倍率乘积为 `0` 时按 [ADR 0100](0100-price-table-meters-and-dimensions.md) 直接记 `0`；未进入目录计价的失败或取消调用不标 `unpriced_reason`；订阅调用永不标记 `unpriced_reason`，缺价时仅不展示等价估算），用量详情须区分套餐 `cost_amount=NULL` 与真正未定价；底层 CLI 自报的 `costUSD` 不作为权威计费依据。1.0.0 升级迁移（`f6a4c2d9e523`）在删除旧 API 密钥连接行前，为历史 `agent-<id>` 账单回填非敏感历史显示名，并将历史裸 `anthropic` 会话调用重标为 `legacy-anthropic` 以与新内置 `anthropic` 供应商清晰区分。

## Considered Options

- **直接按认证方式推断是否计费（OAuth = 免费、API Key = 按量）**：否决。大量官方套餐（如 Agent Plan / Coding Plan）以 API 密钥形态提供包月额度，且部分套餐同时覆盖媒体生成，按认证方式硬绑会把包月套餐误算进现金花费。
- **仅在 Agent 侧使用 `billing_mode`，媒体供应商继续沿用 `multiplier=0`**：否决。同一套套餐凭证同时驱动 Agent 与媒体生成时，会造成同凭证两套计费口径与汇总割裂。
- **采用 CLI 回报的 `total_cost_usd`**：否决。遇到非官方模型或第三方网关时会套用错误的内置价格，且各引擎上报口径不一致。

## Consequences

- 同一实例可同时运行 OAuth 订阅、包月 API 套餐（文本 + 媒体）与按量 API 密钥，用量页按双平面清晰区分现金参考花费与套餐等价估算，不误导创作者。
- 后台托管子会话（`delegate_task`）的用量按子会话所选来源与 `billing_mode` 独立归账。
