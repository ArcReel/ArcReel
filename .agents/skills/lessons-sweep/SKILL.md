---
name: lessons-sweep
description: 巡检上次标记以来的合并记录，更新教训库，按阈值晋升或退出规范，产出一个自动合并的巡检 PR。
disable-model-invocation: true
---

# 教训巡检

你是项目教训库的唯一写入者：核验并计数上次巡检以来的教训候选，按阈值晋升，清理过期条目与失效规则，产出一个巡检 PR。其他入口（`lessons` 自查、复盘、`retro` 等）只提交候选；它们直接改了教训库时，按候选核验并入。

教训库的条目、计数、晋升与退出规则见 [rules.md](references/rules.md)，开工前通读。是否找用户、范围外的缺陷是否开 issue，按 `escalation` 判断。巡检通常无人值守：需要用户的事项开 `needs-triage` issue，其余部分照常推进。

## 1. 开工检查

1. `git fetch origin`。`git rev-parse --is-shallow-repository` 为 `true` 时 `git fetch --unshallow origin`，确认返回 `false` 后再继续：窗口收集和 `git log -S` 反查都依赖完整历史。
2. 用 `gh pr list --state open --limit 1000 --json number,headRefName` 找 head 分支以 `lessons-sweep/` 开头的 open PR（默认只返回 30 条，含首次初始化的 `lessons-sweep/init`）。存在时接手它，本次只处理它，新窗口留给下一次巡检：窗口首尾相接，同一时间只有一份教训库改动。接手路径上的 `gh pr` 命令都显式传入它的 PR 号，在其 head 分支的工作树中改动。先读 PR 上的阻塞评论，用 `gh pr view <PR> --json isDraft,autoMergeRequest,mergeStateStatus,statusCheckRollup` 查看状态：
   - 已开启 auto-merge、没有冲突、required checks 没有失败：确认后结束。
   - 阻塞原因与上次接手时相同：对应的 `needs-triage` issue 仍 open 时补一条评论后结束，还没有 issue 时新开一个；issue 已关闭时按其中的裁决处理，再进入下一项。
   - 其余：rebase 到最新远端默认分支（如 `origin/main`），运行项目约定的 push 前完整检查，`--force-with-lease` push，更新 PR 正文；draft 时 `gh pr ready`，再执行第 6 步第 4 项（初始化 PR 直接开启 auto-merge）。
3. 读项目的 `docs/agents/lessons-sweep.md`：教训库位置、晋升去向、巡检 PR 的合并方式。文件不存在时按 [setup.md](references/setup.md) 提交初始化 PR 后结束，下一次巡检再从该标记起步。
4. 用 `git rev-parse <远端默认分支>` 记下窗口终点。从 `git show <窗口终点>:<教训库>` 顶部的 `<!-- reviewed-through: <SHA> <日期> -->` 取窗口起点，窗口为 `<SHA>..<窗口终点>`。从窗口终点创建 `lessons-sweep/<YYYY-MM-DD>` 分支与工作树，后续改动都在这里。

## 2. 收集候选

窗口内每个合并 PR 都过一遍。合并方式可能混用（squash、rebase、merge commit），所以按提交反查 PR：对 `git log <SHA>..<窗口终点> --first-parent` 的每个提交调用 `gh api repos/{owner}/{repo}/commits/<sha>/pulls`，去重得到 PR 列表。

- PR 上首行为 `<!-- lesson-candidate -->` 的评论（issue comments）。
- 被采纳并修复的审查意见（reviews 与 review comments），以及 PR 内的 fix 提交（squash 合并的 PR 只在其 commits 列表里）。
- 窗口内主线上的 revert 与 `fix` 类型提交。
- 窗口内主线上失败的 CI 运行。

后三类没有现成文字：符合 `lessons` 收尾自查判据的，按其候选格式整理。

## 3. 核验与计数

逐条核验：现象、根因与没拦住的原因由你对照代码、diff 与 CI 日志查证，评论里的结论只作线索。不成立的，以及不符合 `lessons` 收尾自查判据的，丢弃。

成立的候选按「模式」与现有条目比对：同类则追加一条出现记录，否则新建条目，按 rules.md「分组」归类。

## 4. 清理与退出

1. 按 rules.md「过期」删除条目。
2. 按 rules.md「规范退出」清理已做成检查的、架构上已不可能再犯的，以及未通过反事实检验的过时规则。

## 5. 晋升

达到阈值的条目逐一按 rules.md「晋升」裁决去向。注明 issue 号的条目：issue 仍 open 的跳过；已关闭的按其中的裁决处理，采纳就按去向执行，否决就删除条目。按改动规模选执行方式：

- **文字规则**：写进配置中规范对应的文件，体例与相邻规则一致；条目移到「已晋升」区。
- **小而自洽的检查**（一条 lint 规则、一项约定检查、一个测试）：在本 PR 实现，确认它在当前代码上通过、对该教训的反例报错；条目移到「已晋升」区。
- **其余去向**（skill、导航指针、架构文档、需要大面积改动的检查）：按 `escalation`「范围外的真缺陷」开 `ready-for-agent` issue，条目标注「已晋升，见 #<issue>」并移到「已晋升」区。去向是项目 `skills-lock.json` 中有上游来源的 skill 时，issue 写明改动应提交到上游仓库。
- **符合 `escalation` 找用户判据的**：查重后开 `needs-triage` issue，写明选项与推荐；条目留在原组，注明 issue 号。

## 6. 产出 PR

第 3–5 步没有任何改动时，PR 只推进 reviewed-through 标记，下一次巡检就不必重扫同一窗口。依次执行：

1. 把 `reviewed-through` 标记更新为窗口终点的 SHA 与日期，提交全部改动。
2. 运行项目约定的 push 前完整检查直到通过。
3. 创建 PR，标题 `chore(lessons): <YYYY-MM-DD> 教训巡检`。正文列出：新增教训、计数变化、清理的教训、晋升及去向、退出的规则、你自行裁决的事项（各附一行理由）、窗口内 agent 新开的 issue 数（`ready-for-agent` 与 `needs-triage` 分开计数）。
4. PR 只推进标记时，直接按配置的合并方式开启 auto-merge。其余情况调用 `pr-ai-review-loop`，由你担任委派方：需要用户的事项开 `needs-triage` issue，从本 PR 撤下相关改动（条目留在教训库并注明 issue 号），其余照常收敛，follow-up 按 `escalation` 分流。收敛后开启 auto-merge。

## 失败与停止

遇到以下情况时停止，报告停在哪一步、原因与现场：

- reviewed-through 标记缺失、无法解析或不是远端默认分支的祖先；`gh` 认证或 API 访问失败；候选收集不完整；其他在第 6 步第 1 项提交前无法完成的步骤：丢弃分支与工作树，不 push、不建 PR。标记不动，下一次从同一窗口重跑。
- 检查持续失败，或 `pr-ai-review-loop` 硬停时仍有未决事项：push 分支，PR 未创建时创建 draft PR。不开启 auto-merge，在 PR 上评论阻塞原因，下一次巡检在第 1 步接手。

标记只随巡检 PR 合并而推进。
