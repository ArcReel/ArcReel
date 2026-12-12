---
status: accepted
---

# 内嵌创作工具走会话级回环 MCP

独立进程中的引擎无法共享进程内回调。通过本机回环提供与[外部宿主](0065-remote-mcp-trusts-existing-api-keys.md)同源的创作工具，使用可撤销的会话凭证绑定项目和工具范围，无需把实例的长期访问令牌交给每个引擎。

## Considered Options

把所有第三方 MCP 也代理到同一入口可以隐藏上游凭证，却要承担各协议的认证和中继生命周期。直接挂载使配置更简单，代价是该会话的引擎可见所启用服务的凭证。内部密钥仍须[隔离](0027-provider-secrets-banned-from-process-env.md)。
