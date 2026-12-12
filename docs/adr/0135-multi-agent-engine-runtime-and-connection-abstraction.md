---
status: accepted
---

# Agent 引擎负责执行，模型来源单独选择

创作者可以通过订阅、本地程序或供应商模型使用 Agent。引擎负责对话、工具执行与上下文管理，来源决定使用哪个账号或模型。拆开两者使[供应商凭证](0138-provider-credentials-and-api-price-estimates.md)能同时用于创作任务与 Agent，也让不使用 API 密钥的接入保留自己的登录方式。

## Considered Options

沿用单一引擎的私有会话格式会把历史和权限绑定到特定实现。另写一套直接调用模型的对话循环又会重复处理中断、工具和上下文。统一交给引擎执行，按真实能力决定[插话](0028-session-actor-single-task-serialization.md)、[分支](0058-session-branch-prefix-fork.md)和[权限](0139-tool-risk-and-engine-authorization.md)的可用范围。
