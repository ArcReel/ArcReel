---
status: accepted
---

# 按单次请求的计量项估算费用

同一个模型可能同时按输入、输出和时长计量，长上下文还会改变单价。把多个请求加总后再套价会落入错误的档位。按每次[实际请求](0086-video-request-facts-evaluated-once.md)的用量和适用维度查目录价目表，再汇总金额。

## Considered Options

直接采用 Agent 引擎报告的金额更简单，但不同引擎内置的价格和模型别名不一致，经过兼容网关时尤其容易错配。统一用服务端的估算口径，区分价格未知和确实为零。订阅接入如何显示见 [ADR 0138](0138-provider-credentials-and-api-price-estimates.md)。
