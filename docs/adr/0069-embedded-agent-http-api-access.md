---
status: accepted
---

# 内嵌 Agent 用短期凭证适配调用端点

验证和保存自定义端点属于低频系统配置。复用现有 HTTP 接口可以避免为这一项能力复制整套管理工具。启用认证时只授予短期会话凭证，接受长会话可能需要重新取得凭证的代价，避免交出长期访问令牌。

## Consequences

端点适配并不授予账号、令牌和会话控制权，也不改变[项目写入约定](0003-project-writes-through-arcreel.md)。短期凭证在有效期内仍可被冒用，不能传给第三方 MCP 子进程（[ADR 0027](0027-provider-secrets-banned-from-process-env.md)）。
