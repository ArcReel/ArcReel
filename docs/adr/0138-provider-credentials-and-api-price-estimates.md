---
status: accepted
---

# API 密钥由供应商统一管理，用量只按 API 价格估算

Agent 与制作任务可能使用同一份 API 密钥。分开配置会让密钥轮换、模型绑定和用量归属相互脱节。供应商按接入方案独立管理凭证和模型，Agent 直接引用。订阅登录和本地程序没有同样的密钥语义，保留独立接入方式。

## Considered Options

- 同一方案自动轮换多套凭证。这样无法预知任务使用哪个账号，也可能破坏[供应商素材的授权范围](0110-asset-library-binding-confirmed-by-credential-digest.md)。每个方案由用户选定一套生效凭证，既有[会话绑定](0133-agent-session-config-and-credential-isolation.md)独立保持。
- 根据认证方式推断费用，或另算订阅的等价金额。API 密钥也可能对应订阅，同时展示两种金额容易误读为实际支出。

## Consequences

按接入的计费方式区分订阅内用量，订阅不计入金额。其他调用按[API 价格估算](0100-price-table-meters-and-dimensions.md)，未知价格保持未知。估算用于辅助选择，不参与授权，也不作为执行前必须兑现的报价。
