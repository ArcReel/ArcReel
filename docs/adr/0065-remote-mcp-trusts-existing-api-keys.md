---
status: accepted
---

# 外部 MCP 沿用高信任的访问令牌

自托管实例已有可撤销的访问令牌。外部 MCP 要求持有该令牌，即使工作台关闭登录也不接受匿名调用。另设一套工具权限无法限制同一令牌通过其他接口已有的访问能力。

## Consequences

工具清单限定提供哪些创作能力，访问令牌不分权限档位。ArcReel 声明[风险类别](0139-tool-risk-and-engine-authorization.md)，由外部宿主授权，无需返回工作台确认。所有调用仍受[写入边界](0003-project-writes-through-arcreel.md)约束。
