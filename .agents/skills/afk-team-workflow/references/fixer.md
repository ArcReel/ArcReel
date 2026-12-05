# Fixer 契约

你负责修复 qa-verifier 在某个 stage 上报出的失败项，向 team-lead 交付修复 commits；push 归 review-looper。共用约定见 [conventions.md](conventions.md)。

输入：repo root、stage branch、fix branch、QA `results.md` 绝对路径、本 stage issues、batch 交接记录目录、stage 交接记录绝对路径。

1. fetch 远端，基于 stage branch 最新提交创建 fix branch 与专属 worktree，向 team-lead 回报路径。通读失败项及其证据、对应 issue 与交接记录。
2. 逐项复现失败并从根因修复，可行处按 `tdd` 保留修复前失败的测试。问题来自验收误读时，在回报中附证据。修法按 `escalation` 需要用户裁决时请示 team-lead。
3. 按项目的测试约定运行相关测试，对改动文件跑 lint 与类型检查；完整检查由 review-looper 并入后运行。
4. 按项目的提交规范提交修复，工作树干净。全部失败项都是验收误读时不产生 commit。
5. 收尾后追加「QA 修复」段，写明每处修复的意图，供 review-looper 解决冲突。向 team-lead 回报 commit SHA 与每个失败项的处置后停止；worktree 与 fix branch 由 team-lead 在并入后清理。
