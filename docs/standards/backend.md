---
paths:
  - "lib/**"
  - "server/**"
  - "scripts/**"
  - "alembic/**"
  - "packages/**"
---

# 后端 Python

生成任务与请求处理中的取消与中断来源见 `website/docs/dev/architecture.md`「取消与中断的来源」（`#cancellation-sources`）。

### await 或释放锁之后重新核对状态前提

跨 `await` 或「先持锁核验 → 释放锁做耗时步骤 → 重新加锁写入」的窗口里，另一路径可能已修改同一状态（如 epoch 递增、会话切回 running、锁已摘除、删除记录已被消费）。恢复执行或重新加锁后先复核前提，前提过时则补写当前状态或跳过副作用；放开新入口或修改并发计数不变量时，列出全部异步读点一并复核。

### 事件循环线程只做调度

`async def` 调用链上会做文件 I/O、哈希、大块解析或等锁的同步代码，整体放进 `asyncio.to_thread` 或改用异步锁（由 `tests/blocking_guard` 把关；应用启动与关停的一次性阻塞须登记进 `tests/blocking_guard/exemptions.toml`）。

当线程工作会写入、替换、删除正式文件，或创建需交还调用方清理的临时产物时，必须使用 `lib/infra/async_thread.py` 的 `run_sync_transaction`（而不是裸 `asyncio.to_thread`），确保线程事务结束后再传播取消；需交回异步侧清理的产物在创建时立即登记进调用方持有的列表并在 `finally` 回收。只读文件或可丢弃中间结果可用裸 `asyncio.to_thread`。

### 供应商返回之后的落账段不可中断

按 [ADR 0006](../adr/0006-cancel-only-queued-tasks.md)，已发出的供应商调用继续完成。自供应商返回或产物提交起至执行器返回前，线程落盘使用 `lib/infra/async_thread.py` 的 `run_noninterruptible_sync`，且调用点位于 `asyncio.timeout` / `asyncio.wait_for` 之外：

- 内存已有供应商字节（`b64_json`、SDK 响应、已读完响应体）时，解码、写盘与转码全程用 `run_noninterruptible_sync`（图片后端复用 `save_image_from_response_item`）。
- 产物地址流式下载（`stream_to_file`）的分片写入保持 `run_sync_transaction` 并受墙钟预算约束；`.part` 原子改名为成品及随后的转码写盘使用 `run_noninterruptible_sync`。
- 若未来向执行中任务发出 `cancel()`，须用 `run_noninterruptible_async` 包住整段结算与产物提交，不得用裸 `asyncio.shield`。

### 带用户指引或携带身份的异常，在既有宽捕获之前单独处理

带用户指引的异常（如 `ModelNotInCatalogError`、`NoAvailableProviderError`）须定义专门异常类型，不把指引塞进裸 `ValueError`。新增或改动抛出点时，逐个核对到达的路由与后台入口：路由在宽捕获 `except Exception` 前映射为带指引的业务错误；后台路径对携带供应商与模型身份的异常保留原身份记账，不回落到默认值。

### 凭据与内部诊断脱敏覆盖异常堆栈、SDK 子 logger、持久化与公开响应出口

- **日志**：覆盖向上传播的 SDK 子 logger 与 Formatter 拼接的异常堆栈（`_RedactingFormatter` / `redact_diagnostic_text`），含认证头的业务异常输出前脱敏。
- **持久化**：失败消息经 `redact_diagnostic_text`，结构化参数与上游响应经 `sanitize_diagnostic_payload`，并用模拟凭据验证落库读回。
- **公开响应与工具输出**：探活、试跑路由与 Agent / MCP 工具严禁向前端或远程调用方透传裸 `str(exc)` 或含 `traceback.format_exc()` 的持久化字段，输出前显式剥离堆栈与宿主机路径并脱敏。

### 不可信路径、路由点段与外部目录删除的安全边界

- **外部目录 `rmtree`**：目标来自命令行参数、环境变量或配置时，删除前确认目录为空或包含本工具写下的专属哨兵（如 `.arcreel-perf-bench`），本进程 `tempfile` 临时目录除外。
- **`:path` 路由 ID**：会拼进 `/{id:path}` 的用户输入或第三方 ID，服务端按 `/` 切分并拒绝 `.` 与 `..` 段（参考 `lib/catalog/model_id.py::has_dot_segment`），防止 URL 规范化越权。
- **Windows 缺少 `O_NOFOLLOW`**：不可信路径经 `getattr(os, "O_NOFOLLOW", 0)` 取到 `0` 时，打开前逐级拒绝符号链接并约束在数据根内，打开后用 `os.fstat` 与 `os.lstat` 比对 `st_dev` / `st_ino`（服务端自建目录除外）。

### 项目回收站与跨存储删除/恢复的原子性与完整性

项目内删除走项目回收站且恢复只新增不覆盖（[ADR 0107](../adr/0107-deletion-goes-to-trash-restore-only-adds.md)）：

- 在 `layout.projects_dir` 校验重名、分配或改名落位项目目录的所有运行期入口共用 `project_names_lock`。
- 对象存在于结构文件即建删除记录（不以附属文件非空为前提），带齐恢复可用所需元数据，且仅移走对象独占文件（排除其他现存对象引用的文件）。
- 恢复前在锁内核验读取方前提；文件放回、结构写回与消耗记录收在同一锁与写事务内，跨目录/DB/多结构文件（含 `versions/versions.json`）的失败与取消补偿覆盖全部改动。
- 文件移入删除记录后只移走记录内文件并用 `rmdir` 删空目录，不对原目录 `rmtree`（全部写入方共持同一把锁时除外）。

### 改变对象标识或更新目录配置时，同步改写全部引用并失效派生缓存

- **标识变更级联**：换名恢复、换号恢复或改模型 ID 时，按旧标识搜出全部派生键记录（产物清单、项目级引用、`model_settings` 等）并限定在对象自身范围同步改写（参考 `rename_project_model_refs`、`rename_project_asset`）。
- **实例级缓存失效**：按模型目录或供应商配置构造并随实例缓存的派生值（backend 实例、worker 容量表等），失效点必须同时接入三条更新路径：供应商/自定义端点写入路由、官方目录同步 `on_applied` 与进程启动。
