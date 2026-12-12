---
status: accepted
---

# 运行时状态共用一个关系数据库

任务、用量与会话曾各用独立的 SQLite 数据库，跨库无法共享事务，也无法让同一部署整体切换到 PostgreSQL。三者共用一个异步关系数据库，接受统一迁移和数据访问层的成本。项目正文与元数据仍随项目保存，让作品可以独立[归档和迁移](0119-archives-carry-content-not-storage-locators.md)。

## Consequences

预留运行时记录的用户归属可以避免日后给大表逐行补录。仅有归属记录不足以提供多租户隔离。
