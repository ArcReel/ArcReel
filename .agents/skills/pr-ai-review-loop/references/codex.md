# Codex

快照 login `chatgpt-codex-connector`，REST login `chatgpt-codex-connector[bot]`。PR 打开时自动审查，后续 push 不保证；手动命令 `@codex review`。所有 PR 都读取并处置 Codex 自发提交的实质发现。

## 触发

**主审**：每次 push 后，当前 HEAD 没有完成信号、也没有表示正在审查的 `eyes` 时，发送 `@codex review`。等待一律用 `wait.sh ... --wait-codex`。

**定向**：普通 PR 只等主审。下列任一条件成立时，把 Codex 纳入本轮必要审查：

- 主审对当前变更有覆盖缺口（见其 reference）。按回执中的未审范围提问。
- diff 改变了 `review-bots.json` 中 `codex_high_risk_behaviors` 列出的任一行为。把实际入口、跨边界的操作和预期结果写成端到端问题，合并到一次请求。

在顶层评论首行写 `@codex review`，下一行写 HEAD 和具体问题。同一前提只请求一次，只有相关修复改变了问题前提时才重审；接力或无关 push 沿用已确认的结论。请求后用 `wait.sh ... --wait-codex` 等待；返回 `codex_result` 时重新 poll 核实覆盖。

定向条件都不成立时，Codex 的缺席、失败或挂起都不需要等待、补发或记故障。

## 覆盖完成

请求之后、对应 HEAD 的完成信号之一（新信号由 `is_new` 标示）：

- 带 `### 💡 Codex Review` 的 review；或空 body 的 `COMMENTED` review，且本轮没有新 inline。
- `has_pass_marker` 且 `reviewed_current_head == true` 的顶层通过评论。
- 标记本 HEAD 的已完成 review summary。
- 可确认属于本 HEAD 的 `+1` reaction。新 push 后的 `eyes` 表示正在重审，上一 HEAD 的 `+1` 不能沿用。`last_push_at` 是 commit 时间，早于实际 push：只有 reaction、没有带 `Reviewed commit` 的回执时，确认它晚于 push 再采信。

定向审查还要读取结果，确认提出的问题已被回答。

## 发现入口

非 ack 的 inline，以及 `has_body_finding == true` 的 review body。P0/P1 优先处理。

## 反馈

每条 inline 发现末尾的 `Useful? React with 👍 / 👎.` 是 Codex 收集有用性的渠道。定性后给该 inline 加 reaction：发现成立（缺陷与存量）用 `+1`，YAGNI、nitpick 与误报用 `-1`；reaction 不代替回复。review body 中的发现只在 PR 顶层回复。

```bash
gh api -X POST repos/<owner>/<repo>/pulls/comments/<id>/reactions -f content=-1
```

## 专属故障

- 本轮必要的 Codex 在请求后仍报告审查失败（`codex.failed_current_head`）：交接。
- 出现配额提示且其后没有成功审查：本 PR 停用 Codex，不等待恢复，在退出汇报中记录覆盖缺口。
