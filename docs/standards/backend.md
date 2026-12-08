---
paths:
  - "lib/**"
  - "server/**"
  - "scripts/**"
  - "alembic/**"
  - "packages/**"
---

# 后端 Python

### await 或释放锁之后重新核对状态前提

跨 `await` 或「持锁核验 → 释放锁耗时 → 重新加锁写入」窗口内，另一路径可能已修改同一状态（如 epoch 递增、会话切回 running、锁已摘除、删除记录已消费）。恢复或重新加锁后先复核前提，过时则补写现态或跳过副作用；放开新入口或修改并发计数不变量时一并复核全部异步读点。

### 供应商返回之后的落账段不可中断

线程写盘与取消边界按 `lib/infra/async_thread.py` 两档划分（取消来源见[取消与中断的来源](../../website/docs/dev/architecture.md#cancellation-sources)与 [ADR 0006](../adr/0006-cancel-only-queued-tasks.md)）：

- **常规写盘用 `run_sync_transaction`**：线程内写入、替换、删除正式文件，或创建需调用方清理的临时产物时，使用 `run_sync_transaction`（临时产物创建即登记进调用方列表并在 `finally` 回收）；只读或可丢弃中间结果才用裸 `asyncio.to_thread`。
- **供应商返回后用 `run_noninterruptible_sync`**：自供应商返回或产物提交起至执行器返回前，置于 `asyncio.timeout` / `asyncio.wait_for` 之外并改用 `run_noninterruptible_sync`：内存已有响应字节的解码、写盘与转码全程不可中断（图片复用 `save_image_from_response_item`）；`stream_to_file` 分片下载保持 `run_sync_transaction` 并受墙钟预算约束，`.part` 原子改名及后续转码用 `run_noninterruptible_sync`；若对执行中任务 `cancel()`，以 `run_noninterruptible_async` 包住结算与提交，不用裸 `asyncio.shield`。

### 带用户指引或携带身份的异常，在既有宽捕获之前单独处理

带用户指引的异常（如 `ModelNotInCatalogError`、`NoAvailableProviderError`）定义专门异常类型而非裸 `ValueError`。新增或改动抛出点时核对到达的路由与后台入口：路由在 `except Exception` 前映射为带指引的业务错误；后台保留异常携带的供应商与模型身份记账，不回落默认值。

### 凭据与内部诊断脱敏覆盖日志、持久化与公开出口

- **日志与持久化**：覆盖向上传播的 SDK 子 logger 与 Formatter 异常堆栈（`_RedactingFormatter` / `redact_diagnostic_text`）；落库失败消息经 `redact_diagnostic_text`，结构化载荷经 `sanitize_diagnostic_payload`，并用模拟凭据验证落库读回。
- **公开响应与工具输出**：探活、试跑路由与 Agent / MCP 工具输出前显式剥离堆栈与宿主机路径并脱敏，不透传裸 `str(exc)` 或含 `traceback.format_exc()` 的持久化字段。

### 不可信路径、路由点段与外部目录删除的安全边界

- **外部目录 `rmtree`**：目标来自参数、环境变量或配置时，删除前确认目录为空或含本工具写下的专属哨兵（本进程 `tempfile` 目录除外）。
- **`:path` 路由 ID**：拼入 `/{id:path}` 的外部输入按 `/` 切分并拒绝 `.` 与 `..` 段（参考 `lib/catalog/model_id.py::has_dot_segment`）。
- **Windows 缺少 `O_NOFOLLOW`**：`getattr(os, "O_NOFOLLOW", 0)` 为 `0` 时，打开不可信路径前逐级拒收符号链接并约束在数据根内，打开后以 `os.fstat` / `os.lstat` 比对 `st_dev` / `st_ino`（服务端自建目录除外）。

### 项目回收站与跨存储删除/恢复的原子性与完整性

项目内删除经项目回收站，恢复只新增不覆盖（[ADR 0107](../adr/0107-deletion-goes-to-trash-restore-only-adds.md)）：

- 在 `layout.projects_dir` 校验重名、分配或改名落位的所有运行期入口共用 `project_names_lock`。
- 对象存在于结构文件即建删除记录（带齐恢复元数据），仅移走对象独占文件（排除其他现存对象引用），移入后仅用 `rmdir` 删空目录、不对原目录 `rmtree`（全部写入方共持同锁时除外）。
- 恢复前在锁内核验读取方前提；文件放回、结构写回与消耗记录收在同一锁与写事务内，跨目录/DB/多结构文件（含 `versions/versions.json`）的失败与取消补偿覆盖全部改动。

### 标识变更同步改写派生引用，目录与配置更新接入三条缓存失效路径

- **标识变更级联**：换名恢复、换号恢复或改模型 ID 时，按旧标识搜出对象自身范围内的全部派生键记录（产物清单、项目级引用、`model_settings` 等）同步改写（参考 `rename_project_model_refs`、`rename_project_asset`）。
- **实例级缓存失效**：随目录或供应商配置派生的实例级缓存（backend 实例、worker 容量表等），失效点须同时接入供应商/自定义端点写入路由、官方目录同步 `on_applied` 与进程启动三条路径。
