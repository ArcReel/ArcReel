---
name: verify-arcreel
description: 在真实运行的隔离 ArcReel 实例上核验交互、视觉与跨层改动：启动隔离实例、用浏览器真实走通用户流程并审视画面、测完清理回收。
---

# 真机验证 ArcReel

从真实用户入口驱动隔离运行的 ArcReel 实例，验证交互、视觉效果与跨层持久化。部署实例冒烟见 [references/deployed-smoke.md](references/deployed-smoke.md)，本地启动排障见 [references/local-run.md](references/local-run.md)。

## 1. 构建并启动隔离实例

在当前 worktree 根目录执行：

```bash
pnpm --dir frontend build
uv run python scripts/local_instance.py start
```

`start` 会使用独立临时数据根、关闭 `.env` 加载并剥离父进程凭据，在本地回环端口同时提供 `frontend/dist` 与后端 API，输出 `data_dir`、`base_url` 与 `log_file`（如需认证态或自定义端口，通过 `--help` 查看参数）。

## 2. 真实浏览器核验

使用可用的浏览器自动化工具访问 `base_url`，按真实用户路径操作待验功能：

- 核对关键交互、页面视觉层次、深浅双主题与动效是否符合设计预期；
- 涉及写入的操作执行刷新回读，确认后端持久化与页面状态一致；
- 核对浏览器控制台无未预期报错、关键接口无异常 4xx/5xx；
- 如需留证或交付对比，保存关键页面截图到临时目录或指定证据目录（不提交到仓库）。

## 3. 回收实例

验证结束后务必停止并回收临时实例与数据根：

```bash
uv run python scripts/local_instance.py stop --data-dir <data_dir>
```
