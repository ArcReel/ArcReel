---
name: setup-arcreel-skills
description: 将当前 Agent 宿主连接到 ArcReel 远程 MCP 服务并验证访问。
---

# 接入 ArcReel

将当前 Agent 宿主连接到 ArcReel，并在当前工作区持久化同一连接配置。

## 配置

1. 检查宿主中名为 `arcreel` 的 MCP 配置与当前工作区的 `.arcreel/settings.json`。两处连接完全一致时复用；值缺失时再询问用户，任一值不一致时请用户选择后同步。
2. 确认 MCP 端点以 `/mcp` 结尾、API Key 以 `arc-` 开头。端点使用 `https`；回环端点可使用 `http`。
3. 写入前检查仓库内的配置文件，如 `.mcp.json` 和 `.arcreel/settings.json`。用 `git check-ignore -v --no-index` 核对仓库内的 `.gitignore` 已忽略这些文件，用 `git ls-files` 核对它们未被跟踪。全局忽略规则和 `.git/info/exclude` 不随仓库分发。若检查不通过，先说明需要的改动，经授权再修改规则或停止跟踪。令牌曾进入提交历史时，请用户撤销并重新创建。
4. 使用宿主的持久配置添加名为 `arcreel` 的 Streamable HTTP 服务，将令牌保存为 Bearer 凭证。若宿主支持 MCP 工具调用超时，设为至少 `600` 秒。
5. 在当前工作区的 `.arcreel/settings.json` 中仅保存同一连接的 `mcp_url` 与 `api_key`。该文件含明文凭证，不要回显或提交。

## 验证

按宿主规定的生效方式加载配置后，无参数调用 `list_projects`。若返回结构化的 `projects` 列表（空列表同样有效），且宿主 MCP 与工作区配置指向同一实例，即表示接入完成。已有配置若已满足上述条件，则无需改写。

从 `tools/list` 核对工具说明和风险，按宿主规则授权。接入验证到此结束。收到创作委托后，用 `list_projects` 返回的名称作 `project`，通过 `get_project_context` 查看待处理清单，按任务选用共享技能。外部宿主按 `poll_after_seconds` 用 `get_generation_status` 查询批次，勿因等待超时重复提交。
