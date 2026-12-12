---
status: accepted
---

# ArcReel 自行维护持久生成队列

生成和多段配音可能持续到用户关闭页面之后。队列复用[运行时数据库](0020-runtime-state-single-async-orm-db.md)，使 SQLite 单机部署和 PostgreSQL 部署都能保留任务进度，无需另起消息服务。

## Considered Options

外部消息代理多一个部署依赖，仅支持 PostgreSQL 的任务库则排除了单机用户。即使换用通用队列，供应商容量、[已提交任务续查](0007-orphan-tasks-not-requeued-on-restart.md)和生成结果归属仍需由 ArcReel 维护。
