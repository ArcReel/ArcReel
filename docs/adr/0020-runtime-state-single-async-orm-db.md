---
status: accepted
---

# 运行时状态合并为单一异步 ORM 数据库

原本 3 个独立的同步 SQLite 数据库（任务队列、API 用量与 Agent 会话）无法通过单个 `DATABASE_URL` 切换到 PostgreSQL，跨库也无法使用外键和事务，且同步驱动会在异步 FastAPI 路由中阻塞事件循环。决定硬切换合并为单一 SQLAlchemy 异步数据库，由一个 `DATABASE_URL` 决定 SQLite（开发）或 PostgreSQL（生产），提供一次性迁移、不保留旧手写 SQL 路径——硬切换避免中间双写态，换来统一事务语义与数据库可切换。

## Consequences

- 迁移不可回滚。一旦所有 Repository 和 Worker 完成异步化改造并依赖单库事务语义，退回多库或同步驱动将意味着重写整个数据访问层。
- 存储边界明确分层：运行时状态存入数据库，项目元数据与剧本仍保存在项目目录中。图片内容版本可以落入对象存储，见 [ADR 0116](0116-remote-content-versions-saved-by-formal-commit-with-object-references.md)。

## 用户归属

任务、用量记录、API 密钥与 Agent 会话等运行时数据带有用户归属。单操作者版本沿用同一个默认用户，[仓储基类](../../lib/db/repositories/base.py) 的 `_scope_query` 提供可见性过滤接缝。底层任务认领等原生 SQL 不经过这个接缝。预留字段避免日后为已使用的大表补加归属列与回填历史数据，尚不足以构成多租户授权。安全部署支持范围见 [安全政策](../../SECURITY.md)。

## 引擎惰性生命周期与单点运行时绑定

[数据库引擎模块](../../lib/db/engine.py)在 import 阶段不解析 `DATABASE_URL`、不创建应用数据目录、不执行旧默认 SQLite 库改名，也不构造引擎或会话工厂。如果把引擎做成 import 期全局单例，仅导入业务模块就会触发磁盘副作用，测试基座也不得不在模块导入前伪造全局库。

默认引擎按需惰性构造，并在应用启动阶段的 `init_db()` 中经工作线程提前完成默认地址解析、旧库改名与引擎初始化，不把同步文件探测推迟到请求期事件循环。`dispose_pool()` 与 `close_db()` 只检查并释放模块自有、且已创建的默认引擎，未初始化时不反向建库，也不关闭调用方通过绑定接缝借入的引擎；跨进程 `fork` 后，子进程仅对已存在的连接池执行 `dispose(close=False)` 丢弃继承连接。

业务模块继续经模块级稳定入口（`async_session_factory`、`safe_session_factory`、`get_async_session`）打开会话，由入口在每次调用时委托当前活跃会话工厂；直接操作引擎的极少数入口通过 `get_async_engine()` 获取。选择单点模块级委托而非为全仓业务模块重写参数透传式依赖注入，是为了保持调用签名简洁稳定；同时将运行时绑定接缝（`bind_runtime_database` / `set_runtime_database`）保存在模块级而非仅依赖 `ContextVar`，确保裸线程池提交与同步包装器（如 `lib/generation/generation_queue_client.py`）观测到同一目标。未绑定状态下获取默认引擎或会话工厂前经由访问守卫接缝（`set_default_database_access_guard`），该守卫不阻断对 `get_database_url()` 的直接调用。需要针对单条路径注入故障的测试仍在被测操作附近做局部替换，不并入全局绑定。
