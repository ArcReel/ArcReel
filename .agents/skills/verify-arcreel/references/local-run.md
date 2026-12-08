# 本地隔离实例排障

`instance.py launch` 复用 `scripts/local_instance.py` 的启动器。后端以 `uvicorn server.app:app` 运行在回环端口上，同一端口提供 `frontend/dist` 与 API。数据根为新建的临时目录，带 `.arcreel-local-instance` 哨兵；`HOME` 与 `CLAUDE_CONFIG_DIR` 指向该目录。进程不加载 `.env`，跳过目录同步与旧日志迁移，并剥离父进程中的供应商密钥和 `DATABASE_URL`。直接使用 Vite 开发服务器可能经固定代理连到其他 worktree 的后端，因此验证只使用 launch 输出的 `base_url`。

- **launch 失败。** 错误输出包含后端日志末尾。如需保留现场，用 `uv run python scripts/local_instance.py start --keep-on-failure` 复现，并查看数据根中的 `backend.log`。
- **迁移未到 head。** launch 会停止实例并报告 `alembic_version` 与 head。先核对 `alembic/versions/` 是否有多个 head，或迁移在启动时是否抛出异常。
- **`health_commit` 不一致。** 实例启动后 HEAD 已移动，或端口上运行的不是本次 launch 的进程。执行 stop 后重新 launch。
- **`source_unchanged` 或 `frontend_served` 失败。** 启动后源码有改动，或 `frontend/dist` 被重建。执行 stop 后重新 launch，不要用 `--skip-build`。
- **`port_owner` 失败。** 端口被其他进程占用或抢占。执行 stop 后不带 `--port` 重新 launch，由内核分配空闲端口。
- **认证实例。** `launch --auth [--password <P>]` 的用户名为 `admin`。对该实例运行 `doctor` 和 `drive.mjs` 时都要传入同一个 `--password`。
- **界面与改动不符。** 确认浏览器打开的是本次 launch 的 `base_url`，且 Doctor 全部通过。
