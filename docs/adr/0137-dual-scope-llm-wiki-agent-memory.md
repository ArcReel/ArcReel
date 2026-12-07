---
status: accepted
---

# 双作用域 LLM Wiki 记忆模型

ArcReel 1.0.0-rc 退役了原绑定 Claude Agent SDK 的原生项目记忆提取机制（原 ADR 0074），将项目记忆与用户记忆统一升级为纯 Markdown 真相源的双作用域 LLM Wiki 模型，对全部智能体引擎与外部 `/mcp` 提供完全一致的读写与检索能力，零额外 LLM/Embedding API 密钥依赖。

## 规则

- **双作用域目录与删除语义**：沿用既有存储位置——项目记忆位于 `<项目目录>/.arcreel/memory/`，删除条目进入项目回收站（见 [ADR 0107](0107-deletion-goes-to-trash-restore-only-adds.md)）；用户记忆位于 `<数据根>/users/<user_id>/memory/`（见 [ADR 0088](0088-data-root-layered-projects-subdirectory.md)）。路径与文件操作由 [agent_memory_paths.py](../../lib/agent/agent_memory_paths.py) 和 [agent_memory_store.py](../../lib/agent/agent_memory_store.py) 统一管理。
- **LLM Wiki 纯 Markdown 结构**：每个作用域以纯 Markdown 文件为唯一真相源，包含目录索引 `index.md`（兼容既有 `MEMORY.md` 索引的 L0 一句话摘要目录）、追加式更新与健康检查日志 `log.md`，以及带轻量 frontmatter 与 `[[wiki-links]]` 互链的主题页面。共享 `AGENTS.md` 与技能固化 Ingest / Query / Lint 维护规程，由当前已认证的智能体自主维护。
- **可重建的跨数据库轻量检索**：检索索引落在 ANSI SQLAlchemy 可移植表 `agent_memory_search_docs`（[agent_memory_search.py](../../lib/agent/agent_memory_search.py)），不依赖 SQLite 专属 FTS 扩展，在 SQLite 与 PostgreSQL 上表现一致。通过界面编辑、工具写入、手动改文件或从回收站恢复后自动增量刷新，随时可从磁盘 Markdown 完整重建。
- **10 个双作用域内置 MCP 记忆工具**：在 [agent_memory.py](../../server/agent_toolset/agent_memory.py) 中按单源声明注册 10 个工具——项目作用域 5 个（`list_project_memory`、`search_project_memory`、`read_project_memory`、`write_project_memory`、`delete_project_memory`）与无项目作用域 5 个（`list_user_memory`、`search_user_memory`、`read_user_memory`、`write_user_memory`、`delete_user_memory`）。完整 10 个工具对主会话、通用子会话与外部 `/mcp` 开放；视觉评审子会话（`role="review"`）仅暴露 6 个只读记忆工具（双作用域的 `list`、`search`、`read`），不暴露写入与删除工具。

## Considered Options

- **继续使用 Claude SDK 原生项目记忆（原 ADR 0074）**：否决。高度绑定单一 SDK，切换到 Codex、Pi 或 ACP 后记忆读写与自动提取立即断裂。
- **内置打包外部记忆守护进程或向量数据库（如 OpenViking / Mem0 / 本地 Embedding 模型）**：否决。增加自托管部署复杂度，且纯订阅用户往往没有额外 Embedding API 密钥；高级用户仍可通过统一 MCP 服务注册表（[ADR 0136](0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）自选接入外部记忆服务。
- **依赖 SQLite FTS5**：否决。ArcReel 生产部署支持 PostgreSQL，硬绑定 SQLite 专属扩展会破坏跨数据库一致性。

## Consequences

- 创作者可在 Web 界面随时查看、编辑或删除双作用域记忆，修改后跨引擎即时可检索。
- 项目记忆独立于 `.agents/skills/` 与 `AGENTS.md` 投影基线（见 [ADR 0128](0128-project-agent-profile-three-way-sync.md)），不随 profile 同步被覆盖，也不随项目归档导出。
