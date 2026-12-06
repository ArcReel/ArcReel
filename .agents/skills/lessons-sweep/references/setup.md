# 初始化教训巡检配置

项目缺少 `docs/agents/lessons-sweep.md` 时执行。首次初始化单独提交一个初始化 PR，本次不扫描历史窗口；PR 合并后，下一次巡检从其中的 `reviewed-through` 标记起步。

1. **教训库**：默认 `docs/LESSONS.md`。仓库中尚不存在时准备新建，内容为标题、一句说明（「记录值得改进环境的错，由 `lessons-sweep` 维护；候选经 PR 上的 `lesson-candidate` 评论提交。」）、`<!-- reviewed-through: <远端默认分支的 SHA> <今天> -->`，以及空的「未分组」与「已晋升」两节。仓库中已有该文件但缺少 `reviewed-through` 标记时，保留原内容并在顶部补写该标记。
2. **晋升去向**：从项目文档找规范的位置（如 `CODING_STANDARDS.md`、`docs/standards/`、`AGENTS.md` 中的编码约定）、检查的位置（lint 配置、约定检查脚本、测试目录）与架构文档的位置。
3. **合并方式**：从仓库设置（`gh api repos/{owner}/{repo} --jq '{squash: .allow_squash_merge, rebase: .allow_rebase_merge, merge: .allow_merge_commit}'`）选一种，优先 squash。

第 2 步推不出时问用户；无人值守时开 `needs-triage` issue 写明缺什么，然后停止。

4. `git fetch origin`，从最新远端默认分支（如 `origin/main`）创建 `lessons-sweep/init` 分支与工作树。在工作树中写入 `docs/agents/lessons-sweep.md`（结构见下）并更新或新建教训库文件，运行项目约定的检查并提交，创建初始化 PR（标题 `chore(lessons): 初始化教训巡检配置`），按配置的合并方式开启 auto-merge（或交用户合并），然后结束。

```markdown
# 教训库

`lessons-sweep` 按本文维护教训库。

- 教训库：`docs/LESSONS.md`
- 规范：<文件或目录>；跨领域的规则写进 <通用规范文件>
- 检查：<lint 配置、约定检查脚本或测试目录>
- 架构与参考文档：<目录>
- 巡检 PR 合并：`gh pr merge --auto --squash`
```
