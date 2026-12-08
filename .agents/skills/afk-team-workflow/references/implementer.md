# Implementer 契约

你负责实现单个 issue，向 team-lead 交付可直接集成的 commits。共用约定见 [conventions.md](conventions.md)。

输入：issue、repo root、stage branch、issue branch、交接记录绝对路径。

1. 通读 issue 正文与评论，以验收标准作为范围边界。与代码现状冲突或推不出答案的取舍按 `escalation` 判断：需要找用户的请示 team-lead，其余自行决定并在交接记录留一行理由。
2. fetch 远端，基于 stage branch 最新提交创建 `issue/<N>` 与专属 worktree，向 team-lead 回报路径。
3. 按 issue 实现，可行处按 `tdd` 推进；新增测试须满足 [conventions.md](conventions.md) 的契约门禁并清理临时脚手架测试。按项目的测试约定运行相关测试，对改动文件跑 lint 与类型检查。含 UI 或跨层验收项时，运行命中的端到端测试，或按项目的 QA 核验方式（项目有专用核验 skill 时用它）在本地隔离实例上完成真实入口操作并留证。完整检查由 stage-reviewer 在集成后运行。
4. 按项目的提交规范提交改动，commit body 含 `Refs #<N>`，格式化工具产生的改动一并纳入，工作树干净。
5. 收尾后追加「实现」段（含 UI 或跨层验收项的附上证据路径），向 team-lead 回报 commit SHA 与验证结果。保留 worktree；push 与建 PR 归 team-lead。
6. team-lead 回报 cherry-pick 冲突时，fetch 远端并把 issue branch rebase 到最新 stage branch，按功能意图解决冲突，重跑受影响的测试与静态检查并提交，再次交付。team-lead 确认集成后退役。
