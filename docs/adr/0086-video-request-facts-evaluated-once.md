---
status: accepted
---

# 预检和执行按实际请求判断能力

项目选择了参考生视频，并不能说明某一镜实际带了几张参考图。分辨率、尾帧和参考输入的组合都可能改变时长或音轨限制。一次判断中的模型、能力、请求参数和估算依据来自同一次解析，避免校验和发送各读一遍配置，得到两套答案。

## Consequences

预检与执行遵循相同规则，预检不冻结未来的请求。排队期间允许改稿，实际提交前要重新判断[生效能力](0104-capability-sources-split-by-dimension.md)。估算金额变化本身不能阻止提交（[ADR 0138](0138-provider-credentials-and-api-price-estimates.md)）。
