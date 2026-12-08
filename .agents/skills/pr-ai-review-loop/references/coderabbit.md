# CodeRabbit

快照 login `coderabbitai`，REST login `coderabbitai[bot]`。PR 打开和后续 push 时自动审查；手动命令 `@coderabbitai resume` / `@coderabbitai review`。

## 触发

`walkthrough.is_paused == true`，且在其 `updated_at` 之后尚未发送 resume 时，发送 `@coderabbitai resume`。其余情况等待自动审查。

## 覆盖完成

`reviewed_current_head == true`，且 `is_in_progress == false`、`is_paused == false`。限流与跳过时的 walkthrough 更新不算审查，脚本已通过 `is_rate_limited`、`is_review_skipped` 排除。

**覆盖缺口**：walkthrough 的 `is_review_skipped`、`is_rate_limited` 或 `quota_alerts` 证实当前变更被跳过或限流，且其后没有成功审查（常见于文件数或 commit 数超出上限、额度用尽）。Codex 启用时按 [codex.md](codex.md)「定向触发」立即请求它覆盖未审范围，记录回执和未审范围；Codex 未启用或也无法覆盖时，列明缺口交委派方裁决。`wait.sh` 返回 `codex_fallback` 即收到了这类回执，按本段核实。文件数多、静默时间长本身不构成缺口。配额提示之后已有成功审查的，按已恢复处理。

## 发现入口

新 inline 与新 review body；`has_outside_diff` 提示正文中有 diff 外的发现，这类发现没有 inline id。`is_ok`、`actionable_count` 只是摘要，不能代替正文；增量审查返回 `Already reviewed` 时两者可能残留上一轮的值。所有实质发现已处置即可收敛，不要求 `actionable_count` 归零。

## 反馈

CodeRabbit 从线程对话中学习，learnings 作用于此后整个仓库的审查。回复留在 inline 线程内，不 `@coderabbitai`，以免为单个 PR 的判断生成全仓 learning。同一类噪声反复出现、项目编码规范尚未覆盖时，直接沉淀为项目编码规范或静态检查规则，或记入 `follow-up`。
