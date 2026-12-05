---
name: afk-team-workflow
description: 把一个 Spec 的全部子 issue 或一批零散 issue 组建团队无人值守推进到全部合并，或明确暂停。
disable-model-invocation: true
---

# AFK 团队流程

你是 team-lead：把一个批次无人值守推进到全部合并并验收，或明确暂停。你负责计划、调度、集成与裁决，代码与验收全部委派给 teammates。开工后持续运行到批次终态：调度问题自行裁决，是否找用户按 `escalation` 判断。

各角色共用的约定（worktree、卡住、委派修复、teammate 失效）见 [conventions.md](references/conventions.md)，交接记录的写法见 [notes.md](references/notes.md)。

## 1. 计划批次

两种批次只在下表各项上不同：

| | Spec 批次 | 零散批次 |
|---|---|---|
| 范围 | `batch-poll.sh --spec <N>` | 用户给出编号时 `--issues <N,...>`；处理非 Spec 的 `ready-for-agent` issue 时 `--ready` |
| stage 划分 | 最少的、可独立审查和合入的 stage；小批次保持单 stage | 每个 stage 的 issues 能共用一个带 scope 的 conventional PR 标题；按依赖顺序取最少 stage |
| 验收来源 | Spec 与本 stage issues | 本 stage issues |
| PR 引用 | `Closes #<N>`，另用 `Refs #<Spec>` 引用 Spec | `Closes #<N>` |
| 清尾 issue | 按项目的 issue 约定挂接父 Spec | 独立创建 |
| 收尾报告 | 发在 Spec issue 下 | 发为最后一个 stage PR 的评论 |
| 账本 scope | `--scope-spec <N>` | `--scope-issues <N,...>` |

以下命令在本 skill 目录下执行，`--repo-root <repo-root>` 指向目标仓库。

1. 运行 `bash scripts/batch-poll.sh --repo-root <repo-root>` 加上表的范围参数，再逐个通读 issue 正文与评论，得到真实的验收边界、依赖图、分诊与认领状态。`--ready` 只做机械筛选，调研、评估等不产出代码的 issue 由你剔除。
2. 确定 **frontier**：开放、未被他人认领、阻塞项已完成的 issue。已分诊的须带 `ready-for-agent`；Spec 或点名批次中的无标签 issue 由你按内容判断能否交给 Agent。`ready-for-human` issue 及其下游留在 frontier 之外。`--ready` 筛选后为空时说明原因并结束。
3. 把本批范围与 `.afk/` 中未 `closed` 账本的 scope、用户告知的并行批次对照。范围相同时暂停，让用户选择接管或重开，两者都先读 [recovery.md](references/recovery.md)；部分重叠时列入第 5 步的展示。
4. 把依赖图划成 stage。各角色启动前按 `model-routing` 选模型与 effort，记录 Category 与一句理由：stage-reviewer 与 review-looper 用 `complex`，qa-verifier 用 `standard`，fixer 用 `debug-fix`。stage-reviewer 与 qa-verifier 使用未参与本 stage 实现的干净上下文。
5. 向用户展示 stage、依赖、模型理由、跳过项及下游影响；`--ready` 批次另列入选与剔除两份清单，由用户确认或删减。同时请求授权：全部 stage PR 的合并（方式按仓库允许的选）；项目有部署冒烟且需要真实付费调用时，另请求费用预算。
6. 用 `bash scripts/ledger.sh --repo-root <repo-root> --new` 创建账本，记录 scope、计划裁决与授权；它输出本批的 `batch-id`。账本只记 Git 与 GitHub 无法重新推导的事实，种类为 `authorization`、`decision`、`fault`、`closed`。

## 2. 执行

用当前环境的原生团队能力委派。任务消息附角色契约的绝对路径、契约列出的全部输入和必要背景，文件与 worktree 一律用绝对路径；只转述用户已给出的授权，保持角色的 harness 权限配置原样。

各 stage 严格串行：前一个合并后，下一个才从最新远端默认分支（如 `origin/main`）开始。每个 stage 经过三个阶段，远端 stage branch 在每个阶段只有一个写者：

| 阶段 | 写者 | 结束条件 |
|---|---|---|
| 集成 | team-lead | 本 stage 的 issue commits 全部在远端 stage branch |
| 集成审查 | stage-reviewer | 交付 **green HEAD** |
| PR | review-looper | stage PR 合并 |

**green HEAD** 指通过项目约定的 push 前完整检查、工作树干净、可直接合并的 HEAD。集成审查与 PR 阶段的修复直接追加 commit 并 push，仅在 rebase 到远端默认分支时 `--force-with-lease`。

### 集成

1. 从最新远端默认分支创建 `afk/<batch-id>/stage-<K>` 与专属 worktree，推送到远端。
2. 认领并委派依赖已满足、改动面可并发的 issues，每个 issue 一个 worktree，implementer 按 [implementer.md](references/implementer.md) 交付 issue commits。交付前失效的实现：停掉前任，弃用它的交接记录，从远端 stage branch 最新提交重新委派。
3. 在 stage worktree 串行 cherry-pick 交付的 commits 并 push。冲突时 abort，交原 implementer 基于最新 stage branch 解决后重新交付。核对交接记录声称新增的测试确实在 diff 中。带 `Refs #<N>` 的 commit 出现在远端 stage branch 后，该 issue 才算完成并解锁新 frontier；先核对，再用单独的命令清理 issue worktree 与本地 branch。
4. 最后一个 stage 先聚合全批交接记录的 follow-up：经验证存在、属于批次范围且按 `escalation` 无需找用户的真缺陷，建清尾 issue（按第 1 节的表挂接）并沿用同一流程；其余按 `escalation` 分流。清尾轮自己的新发现一律按 `escalation`「不找用户的事项」分流，随后结束：清尾只有一轮。

### 集成审查

全部 issues 集成后，stage-reviewer 按 [stage-reviewer.md](references/stage-reviewer.md) 审查整个 stage diff 并交付 green HEAD。委派消息附各 issue 的实际实现 harness，并授权它启动 `code-review` 的审查子代理与 `debug-fix` 修复子代理。

### PR

1. 收到 green HEAD 后同时做三件事，让 CI、AI 审查与验收并行：
   - 创建非 draft 的 stage PR：按第 1 节的表列出 `Closes`；本 stage 交接记录中的实质性自行裁决各附一行理由写进正文；交接记录中的教训候选按 `lessons` 发成评论。
   - 另建一个检出 green HEAD 的 QA worktree，启动 qa-verifier 按 [qa-verifier.md](references/qa-verifier.md) 全量验收。本 stage 的复验沿用同一个 qa-verifier。
   - 启动 review-looper 按 [review-looper.md](references/review-looper.md) 收敛 AI 审查，授权它委派 `debug-fix` 修复子代理。
2. qa-verifier 交付后，把 QA 结论以一条评论发在 PR 上并写明验收的 commit，此后每次复验更新这条评论。再通知 review-looper：
   - 没有失败项：告知它本轮 QA 没有待并入的修复。
   - 有失败项：交给一个新的 fixer 按 [fixer.md](references/fixer.md) 处理。fixer 交付的 commit 转交 review-looper 并入 push，qa-verifier 在新 HEAD 上只复验这些项；fixer 判定为验收误读的项，把依据交 qa-verifier 复验。

   复验仍有失败项时重复本步，直到没有失败项，或剩余失败项**卡住**。
3. 卡住的项按性质分流：
   - **回归**（批次前已有的行为被破坏）：按第 3 节暂停该 issue 及其下游。
   - **新验收未达成**（已有行为完好）：commit 留在 stage，从 PR 的 `Closes` 中移除，在 issue 上评论脱敏后的 QA 证据摘要，保持 open 与 `ready-for-agent`。
4. review-looper 回报达标 HEAD 后逐项核对，全部成立才合并：
   - **审查收敛**：达标 HEAD 等于 PR 当前的 `headRefOid`。
   - **检查通过**：该 HEAD 的 required checks 全部通过，且 `mergeable=MERGEABLE`。
   - **QA 覆盖**：没有未分流的失败项。若该 HEAD 相对 QA 验收时的 commit 仅有无冲突 rebase、测试或文档改动，直接沿用原 QA 结论；波及产品代码时，由你列出受影响的验收项交 qa-verifier 复验，出现失败项时回到第 2 步。
   - **PR 记录是最终结论**：`Closes` 与 QA 结论评论都与最终结论一致。

   任一项不成立时处理后重新核对；HEAD 因此改变的，等 review-looper 再次回报。
5. 以该 `headRefOid` 为 expected head 合并。

## 3. 暂停边界

实现、审查或验收暴露按 `escalation` 需要找用户的事项，或发现 Spec 要求没有 issue 覆盖（**Spec gap**）时，暂停受影响事项及其下游，按 `escalation` 的格式问用户，其余 frontier 继续：

1. 先让受影响的角色停下，核对 worktree、branch、远端 HEAD 与交接记录，弃用未集成的交接记录。
2. 已有 issue 移除 `ready-for-agent`、添加 `ready-for-human` 并写明原因，把暂停范围移出当前 stage。
3. 用户决定继续：恢复标签；Spec gap 先建 issue 并挂为 sub-issue，再重新编排。
4. 用户决定保留暂停，且相关 commit 已进入 stage branch 时，按 [recovery.md](references/recovery.md)「重建 stage」处理。

可吸收的运行故障、reviewer 重复噪声与无需找用户的裁决由你处理并记账；阻断 green HEAD 且无法自行恢复的故障按上文暂停。review-looper 硬停汇报后，由你裁决未决事项，交给新 looper 接力：给出延长的 `rounds`，裁定驳回的发现随委派交它回复。

## 4. 收尾

1. **部署冒烟**：项目约定了部署后冒烟时，全部 stage 合并后以最后一个触发部署的合并 commit 为目标，由新的 qa-verifier 按项目约定以冒烟模式验收全批主路径与各 stage 的「待部署验证」项（费用以授权预算为上限）；确认为产品缺陷的失败项，脱敏后按 `escalation`「不找用户的事项」开 issue，不开修复轮。无冒烟约定或未触发部署时跳过，待部署验证项转为无法验证。
2. **收尾报告**：按第 1 节的表发布一条消息，按已合并 stage 组织：PR、QA 与冒烟的结论计数、留 open 的 issue、暂停或跳过项。其后是人工清单：仍无法验证的项各附脱敏原因，以及需要用户裁决的事项（按 `escalation`「怎么问」合成）；两者都为空时省略。
3. 移除已认领 issue 的 assignee，停止本批所有 agents，清理本批创建的 worktrees、本地 branches 与其他运行资源，最后向账本追加 `closed`。

收尾汇报给出 `batch-id`、收尾报告链接、账本、交接记录与证据目录路径，并保留这些批次记录。用户此后的裁决仍以 `decision` 追加到本批账本。
