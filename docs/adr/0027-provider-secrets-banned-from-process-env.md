---
status: accepted
---

# 供应商密钥按调用和会话隔离

全局环境会把密钥传给无关子进程，也无法表达两个会话使用不同凭证。供应商密钥由 ArcReel 管理，调用或启动会话时只提供其绑定的凭证，不借用或改写操作者的全局命令行配置。

## Consequences

第三方 MCP 服务不能继承供应商密钥或 ArcReel 的内部访问凭证。反过来，直接挂载到引擎的第三方服务配置对该引擎可见，仍需信任运行它的本机程序（[ADR 0136](0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）。
