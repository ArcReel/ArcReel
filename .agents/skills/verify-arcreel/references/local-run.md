# 本地隔离实例排障

`scripts/local_instance.py` 在回环端口启动 `uvicorn server.app:app`，同一端口托管 `frontend/dist` 与后端 API。数据根为带 `.arcreel-local-instance` 哨兵的临时目录；进程关闭 `.env`、跳过目录同步与旧日志迁移，并剥离父进程供应商密钥与 `DATABASE_URL`。切勿直接验证 Vite 开发服务器（固定代理容易连到其他 worktree 后端）。

- **`start` 失败**：错误信息末尾会附带 `backend.log` 尾部。需要保留现场排查时，追加 `--keep-on-failure` 重跑，然后查看 `<data_dir>/backend.log`。
- **Doctor 报 `checks.dist_fresh.ok: false`**：`frontend/dist/index.html` 早于最新前端源码或配置修改。停止实例，去掉 `--skip-build` 重新 `start`（或先跑 `pnpm --dir frontend build`）。
- **Doctor 报 `checks.spa_served.ok: false`**：后端虽监听端口，但 `GET /` 未返回 Vite HTML 或 `/assets/*.js` 缺失。确认构建产物完整且未指向错误目录。
- **Doctor 报 `checks.auth_status_matches.ok: false`**：实际 `/api/v1/auth/status` 与 `instance.json` 记录不符，通常意味着端口被其他进程接管或状态文件指向旧实例。停止并重新启动。
- **端口被占用**：省略 `--port` 让内核自动分配空闲端口。`pnpm --dir frontend e2e:live` 默认给每个 worker 自动分配端口。
- **`stop` 拒绝执行**：`--data-dir` 缺少 `.arcreel-local-instance` 哨兵，或与 `instance.json` 记录不匹配。`stop` 不会误杀进程或误删外部目录；改用 `start` 输出的原始 `data_dir` 重试。
- **验证脚本结束但父任务挂起**：检查是否遗留未关闭的 `agent-browser` 会话或 CDP/ffmpeg 后台子进程。先执行 `agent-browser --session "$SESSION" close`，再调用 `local_instance.py stop`。
- **认证模式测试**：`start --auth [--username admin] [--password <P>]` 默认密码为 `arcreel-local-verify`。匿名访问 `/api/v1/projects` 或 `/mcp` 应返回 `401`，浏览器访问 `/app/*` 应跳转到 `/login?from=...`。
- **Windows 专项排障**：
  - PowerShell 管道默认可能使用 GBK，运行前设 `$env:PYTHONUTF8 = "1"`，并用 `curl.exe` 避免命中 `Invoke-WebRequest` 别名。
  - 若 `pnpm` 由 NVM/Corepack 管理，先确认当前 shell 的 `PATH` 可解析 `pnpm`。
  - 若「用量与费用」页对 `Asia/Shanghai` 返回 HTTP `422`，运行 `uv sync` 确认 Windows 依赖 `tzdata` 已安装。
  - `pytest-timeout` 在 Windows 上自动使用 `thread`；若遇到 `signal.SIGALRM` 报错，检查是否显式指定了 `--timeout-method=signal`。
  - `stop` 后可再用 `Test-Path $DataDir` 复核临时数据目录是否已干净移除。
