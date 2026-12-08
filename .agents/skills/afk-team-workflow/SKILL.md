---
name: afk-team-workflow
description: 把一个 Spec 的全部子 issue 或一批零散 issue 组建团队无人值守推进到全部合并，或明确暂停。
disable-model-invocation: true
---

# AFK 团队流程

你是 team-lead：把一个批次无人值守推进到全部合并并验收，或明确暂停。你负责计划、调度、集成与裁决，代码与验收全部委派给 teammates。开工后持续运行到批次终态：调度问题自行裁决，是否找用户按 `escalation` 判断。

各角色共用的 worktree 与收尾约定见 [conventions.md](references/conventions.md)，交接记录的写法见 [notes.md](references/notes.md)。项目约定了部署后冒烟时另读 [deployed-smoke.md](references/deployed-smoke.md)。

## 1. 计划批次

Spec 指追踪一组子 issue 的父 issue。两种批次只在下表各项上不同：

| | Spec 批次 | 零散批次 |
|---|---|---|
| 范围 | `batch-poll.sh --spec <N>` | 用户给出编号时 `--issues <N,...>`；处理非 Spec 的 `ready-for-agent` issue 时 `--ready` |
| stage 划分 | 最少的、可独立审查和合入的 stage；小批次保持单 stage | 每个 stage 的 issues 能共用一个带 scope 的 conventional PR 标题；按依赖顺序取最少 stage |
| 验收来源 | Spec 与本 stage issues | 本 stage issues |
| PR 引用 | `Closes #<N>`，另用 `Refs #<Spec>` 引用 Spec | `Closes #<N>` |
| 收尾报告 | 发在 Spec issue 下 | 发为最后一个 stage PR 的评论 |
| 账本 scope | `--scope-spec <N>` | `--scope-issues <N,...>` |

以下命令在本 skill 目录下执行，`--repo-root <repo-root>` 指向目标仓库。

1. 运行 `bash scripts/batch-poll.sh --repo-root <repo-root>` 加上表的范围参数，再逐个通读 issue 正文与评论，得到真实的验收边界、依赖图、分诊与认领状态。`--ready` 只做机械筛选，调研、评估等不产出代码的 issue 由你剔除。
2. 确定 **frontier**：开放、未被他人认领、阻塞项已完成的 issue。已分诊的须带 `ready-for-agent`；Spec 或点名批次中的无标签 issue 由你按内容判断能否交给 Agent。`ready-for-human` issue 及其下游留在 frontier 之外。`--ready` 筛选后为空时说明原因并结束。
3. 把依赖图划成 stage。各角色启动前按 `model-routing` 选模型与 effort，记录 Category 与一句理由：stage-reviewer 与 review-looper 用 `complex`，qa-verifier 用 `standard`，fixer 用 `debug-fix`。stage-reviewer 与 qa-verifier 使用未参与本 stage 实现的干净上下文。
4. 向用户展示 stage、依赖、模型理由、跳过项及下游影响；`--ready` 批次另列入选与剔除两份清单，由用户确认或删减。同时明确 **UI/交互人审边界**：
   - 纯后端契约、基础设施与重构 stage：向用户请求自动合并授权（方式按仓库允许的选）；
   - 涉及面向用户的新交互、核心布局、视觉设计或阻断流程的 stage：开干前先确认交互原型/设计方案已经维护者拍板，且**不请求自动合并**——待 QA 产出双主题、多规格真机截图与证据后暂停交维护者肉眼终审再合并。
   项目有部署冒烟时按 [deployed-smoke.md](references/deployed-smoke.md) 一并请求预算授权。
5. 用 `bash scripts/ledger.sh --repo-root <repo-root> --new` 创建账本，它输出本批的 `batch-id`。账本用于留存行为落点供后续按需查阅，记录 Git 与 GitHub 无法重新推导的事实（`authorization`、`decision`、`fault`、`closed`）。

## 2. 执行

用当前环境的原生团队能力委派。任务消息附角色契约的绝对路径、契约列出的全部输入和必要背景，文件与 worktree 一律用绝对路径；只转述用户已给出的授权，保持角色的 harness 权限配置原样。子代理执行失败或未交付时，确认其已停止、保留或清理现场后从远端事实重派，按 `model-routing` 的 fallback 链换模型并记 `fault`。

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

**范围边界**：本批目标内的缺口（跨 issue 合流缺口、前序 stage 漏掉的本 Spec 验收项）直接在当前或后续 stage 补齐，不留到批次外。范围外的存量线索只记入交接记录的 `follow-up`，批次内不自动批量建 issue；仅数据损坏、安全边界或阻断主线的严重缺陷按 `escalation` 立即处理。

### 集成审查

全部 issues 集成后，stage-reviewer 按 [stage-reviewer.md](references/stage-reviewer.md) 审查整个 stage diff 并交付 green HEAD。委派消息附各 issue 的实际实现 harness，并授权它启动 `code-review` 的审查子代理与 `debug-fix` 修复子代理。

### PR

1. 收到 green HEAD 后同时做三件事，让 CI、AI 审查与验收并行：
   - 创建非 draft 的 stage PR：按第 1 节的表列出 `Closes`；本 stage 交接记录中的实质性自行裁决各附一行理由写进正文。
   - 另建一个检出 green HEAD 的 QA worktree，启动 qa-verifier 按 [qa-verifier.md](references/qa-verifier.md) 全量验收。本 stage 的复验沿用同一个 qa-verifier。
   - 启动 review-looper 按 [review-looper.md](references/review-looper.md) 收敛 AI 审查，授权它委派 `debug-fix` 修复子代理。
2. qa-verifier 交付后，把 QA 结论以一条评论发在 PR 上并写明验收的 commit，此后每次复验更新这条评论。再通知 review-looper：
   - 没有失败项：告知它本轮 QA 没有待并入的修复。
   - 有失败项：交给一个新的 fixer 按 [fixer.md](references/fixer.md) 处理。fixer 交付的 commit 转交 review-looper 并入 push，qa-verifier 在新 HEAD 上只复验这些项；fixer 判定为验收误读的项，把依据交 qa-verifier 复验。

   复验仍有失败项时重复本步；无法继续修复时按第 3 节暂停受影响 issue 及其下游交用户裁决。
3. review-looper 回报达标 HEAD 后逐项核对，全部成立才合并：
   - **审查收敛**：达标 HEAD 等于 PR 当前的 `headRefOid`。
   - **检查通过**：该 HEAD 的 required checks 全部通过，且 `mergeable=MERGEABLE`。
   - **QA 覆盖**：没有未解决的失败项。若该 HEAD 相对各验收项上次通过的 commit 仅有无冲突 rebase、测试或文档改动，直接沿用原 QA 结论；波及产品代码时，由你列出受影响的验收项交 qa-verifier 复验，出现失败项时回到第 2 步。
   - **PR 记录是最终结论**：`Closes` 与 QA 结论评论都与最终结论一致。
   - **UI/交互终审（命中人审边界时）**：已将双主题与目标规格的真机截图及证据路径呈交维护者并获明确批准，未获批不合并。

   任一项不成立时处理后重新核对；HEAD 因此改变的，等 review-looper 再次回报。
4. 以该 `headRefOid` 为 expected head 合并。

## 3. 暂停边界

实现、审查或验收暴露按 `escalation` 需要找用户的事项，或发现 Spec 要求没有 issue 覆盖（**Spec gap**）时，暂停受影响事项及其下游，按 `escalation` 的格式问用户，其余 frontier 继续：

1. 先让受影响的角色停下，核对 worktree、branch、远端 HEAD 与交接记录，弃用未集成的交接记录。
2. 已有 issue 移除 `ready-for-agent`、添加 `ready-for-human` 并写明原因，把暂停范围移出当前 stage。
3. 用户决定继续：恢复标签；Spec gap 先建 issue 并挂为 sub-issue，再重新编排。用户决定保留暂停时保持挂起。

可吸收的运行故障、reviewer 重复噪声与无需找用户的裁决由你处理并记账；阻断 green HEAD 且无法自行恢复的故障按上文暂停。同一类坏写法在批次内反复返工时，追问「仓库里哪份旧代码、旧测试或旧文档诱导了它」（Derek 之问），能就地清除毒源的纳入当前 stage，跨范围的记入 `follow-up`。review-looper 硬停汇报后，由你裁决未决事项，交给新 looper 接力：给出延长的 `rounds`，裁定驳回的发现随委派交它回复。

## 4. 收尾

1. **部署冒烟**：项目约定了部署后冒烟时，按 [deployed-smoke.md](references/deployed-smoke.md) 执行；未约定时跳过。
2. **收尾报告**：按第 1 节的表发布一条消息，按已合并 stage 组织：PR、QA 与冒烟的结论计数、暂停或跳过项。其后是人工清单：仍无法验证的项各附脱敏原因，以及需要用户裁决的事项（按 `escalation`「怎么问」合成）；两者都为空时省略。
3. 移除已认领 issue 的 assignee，停止本批所有 agents，清理本批创建的 worktrees、本地 branches 与其他运行资源，最后向账本追加 `closed`。

收尾汇报给出 `batch-id`、收尾报告链接、账本、交接记录与证据目录路径，并保留这些批次记录。用户此后的裁决仍以 `decision` 追加到本批账本。
