# 本地隔离实例排障

`instance.py launch` 复用 `scripts/local_instance.py` 的启动器。后端以 `uvicorn server.app:app` 运行在回环端口上，同一端口提供 `frontend/dist` 与 API。数据根为新建的临时目录，带 `.arcreel-local-instance` 哨兵；`HOME` 与 `CLAUDE_CONFIG_DIR` 指向该目录。进程不加载 `.env`，跳过目录同步与旧日志迁移，并剥离父进程中的供应商密钥和 `DATABASE_URL`。直接使用 Vite 开发服务器可能经固定代理连到其他 worktree 的后端，因此验证只使用 launch 输出的 `base_url`。

- **launch 失败。** 错误输出包含后端日志末尾。如需保留现场，用 `uv run python scripts/local_instance.py start --keep-on-failure` 复现，并查看数据根中的 `backend.log`。
- **迁移未到 head。** launch 会停止实例并报告 `alembic_version` 与 head。先核对 `alembic/versions/` 是否有多个 head，或迁移在启动时是否抛出异常。
- **`health_commit` 不一致。** 实例启动后 HEAD 已移动，或端口上运行的不是本次 launch 的进程。执行 stop 后重新 launch。
- **`source_unchanged` 或 `frontend_served` 失败。** 启动后源码有改动，或 `frontend/dist` 被重建、构建戳与 launch 时不一致。执行 stop 后重新 launch，不要用 `--skip-build`。
- **`--skip-build` 被拒绝。** 缺少构建戳 `frontend/dist/.verify-arcreel-build.json`，或 dist 由其他 worktree 构建，或构建后 `frontend/src`、`public`、`index.html`、`package.json`、`pnpm-lock.yaml`、`vite.config.*`、`tsconfig*.json` 有改动。去掉 `--skip-build` 重新构建；这项检查发生在启动进程之前。
- **Doctor 输出 `aborted_before_http: true`。** 本地身份、端口归属或数据隔离检查未通过，Doctor 没有访问实例。不要绕过：确认 `--data-dir` 是 launch 输出的数据根本身（不是拷贝来的状态文件），进程仍在，再按失败项处理。
- **`stop` 拒绝执行。** `--data-dir` 与 `instance.json` 记录的规范数据根不一致，或缺少哨兵、`verify-arcreel.json`，或 sidecar 与状态文件不是同一实例。此时 `stop` 不终止任何进程、不删除任何目录。改用 launch 输出的 `data_dir`；确实遗留的进程按 pid 人工核对后再处理。
- **`port_owner` 失败。** 端口被其他进程占用或抢占。执行 stop 后不带 `--port` 重新 launch，由内核分配空闲端口。
- **认证实例。** `launch --auth [--password <P>]` 的用户名为 `admin`。对该实例运行 `doctor` 和 `drive.mjs` 时都要传入同一个 `--password`。认证实例上的 Doctor 不是纯只读：`auth_state` 会调用 `/api/v1/auth/token` 签发一个 JWT，并在登录日志中写入一条记录；它不修改项目数据。`drive.mjs` 每个浏览器上下文也会登录一次。
- **界面与改动不符。** 确认浏览器打开的是本次 launch 的 `base_url`，且 Doctor 全部通过。
