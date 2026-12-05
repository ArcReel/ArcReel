# 接管与重建

## 接管未收尾批次

新 team-lead 需要依据持久化事实接管批次，或用户要求恢复、重新对账时读本节。同一会话内续跑直接沿用当前上下文。

1. 读 `.afk/<batch-id>.jsonl` 取回 scope，查询远端 issues、stage PR 与 branch。issue 标签是暂停状态的事实来源，账本只补充原因。
2. 停止旧 agents，清理本批残留的本地 worktrees、branches 与未集成的交接记录。
3. 以远端事实续接：已合并的 stage 进入下一 stage；其余从远端 stage branch 上带 `Refs #<N>` 的 commits 得到已完成 issues，远端没有的改动视为未完成，未交付的 fixer 修复同样重做。open PR 从其远端 HEAD 重建 stage worktree，交给新的 review-looper 接力；QA 进度读 PR 上的 QA 结论评论：没有评论时全量重做，有评论时按 SKILL.md「QA 覆盖」处理。
4. 前任会话中的合并授权与费用预算不继承：首次合并前重新请求未完成 stage 的合并授权，部署冒烟前重新请求费用预算。

用户选择重开时：关闭在途 stage PR，停止本批 agents，清理本批创建的 worktrees、本地 branches 和其他运行资源，追加 `closed`，再从 SKILL.md 第 1 节计划新批次。

## 重建 stage

用户决定保留暂停、且相关 commit 已进入 stage branch 时执行。此时本 stage 没有其他写者，由 team-lead 执行：

1. 重建前记下原 stage HEAD；从最新远端默认分支重新 cherry-pick 保留的 issue commits，以 `--force-with-lease` push，已有 PR 同步更新 `Closes`。
2. 从集成审查重新开始，把原 stage HEAD 交给 stage-reviewer 取回对保留 issue 仍成立的修复；原 PR 沿用，QA 全量重做。
