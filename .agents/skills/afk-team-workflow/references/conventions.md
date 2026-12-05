# 角色共用约定

各角色契约引用本页。

## Worktree

- git 命令一律用 `git -C <worktree 绝对路径>`。
- 服务端口与数据目录和其他 worktree 隔离；临时数据与辅助文件放在 `/tmp` 下的独立目录，worktree 内只保留本次改动。
- 收尾时停止自己启动的进程、释放端口，并清理临时目录与不再需要的 worktree（用 `git worktree remove`）。

## 收尾

交付前按 `lessons` 自查，按 [notes.md](notes.md) 追加自己的段落，再向 team-lead 回报。
