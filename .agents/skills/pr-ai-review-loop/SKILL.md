---
name: pr-ai-review-loop
description: 用户或上层流程要求启动或继续一个 PR 的审查与修复循环时使用：等待审查机器人（CodeRabbit、Codex、CodeQL）、处置发现、修复并 push，直到可合并。以 GitHub reviewer 身份产出审查意见或只处理单条评论时不用。
---

# PR AI 审查收敛

以可合并的代码质量为目标。**收敛**指每条发现都有处置，而不是所有机器人都停止提建议。

**委派方**指发起循环的用户或上层流程；同时收敛多个 PR 时，按 PR 逐个委派独立子代理执行本流程。进入前确认已有非 draft PR，checkout 到它的最新 HEAD，并理解 PR 的验收边界；创建 PR、转为 ready 和合并归委派方。修复怎样进入分支也由委派方约定：追加 commit，或并入已有 commit 后 `git push --force-with-lease`；没有约定时追加 commit。

## 0. 读取配置

读项目的 `docs/agents/review-bots.json`：启用了哪些机器人、各自的角色和项目策略。文件不存在时先按 [setup.md](references/setup.md) 初始化。随后读每个已启用机器人的 reference：[CodeRabbit](references/coderabbit.md)、[Codex](references/codex.md)、[CodeQL](references/codeql.md)。脚本直接读取该配置，未启用的机器人不查询、不等待、不解析。

## 循环

以下命令在本 skill 目录下执行，`<repo-root>` 指向目标 PR 的 checkout。

```bash
bash scripts/poll.sh --repo-root <repo-root> <PR>
bash scripts/query.sh --repo-root <repo-root> <PR> details <id>...
bash scripts/wait.sh --repo-root <repo-root> <PR> [--wait-codex]
bash scripts/round.sh --repo-root <repo-root> <PR> mark --implemented <n> --pushback <n> --note "根因与处置"
```

每次从第 1 步开始：

1. **拉取状态。** 运行 `poll.sh`。索引用于定位，正文经 `query.sh` 按需读取。`no_change` 只表示索引未变；上下文丢失时用 `query.sh ... index` 恢复。
2. **处理已成立的事项。** 按各机器人 reference 核对触发条件，命中时发送请求。有新发现、失败的检查或新安全告警时，按下文处置这一批。
3. **没有可执行的动作时等待。** 先核对完成条件，满足即退出。仍缺必要结果时前台运行 `wait.sh`；在等 Codex 的结果时加 `--wait-codex`，否则只有表态（reaction）的通过不会让它返回。它在出现入口时还没有的可行动事项时返回 `WAIT_READY: <原因>`，`WAIT_TIMEOUT` 同样回到第 1 步；入口时已成立的事项不会让它返回，所以第 2 步要先做完。

**触发命令**：同一 HEAD 的同种命令只发一次，命令单独置于评论开头；发送前用 `own_trigger_comments` 与 `last_push_at` 核对。每次 push（含改写历史后的 force push）后重新核对各主审对当前 HEAD 的覆盖；只回复、不改 HEAD 时，已确认的覆盖仍有效。

### 处置一批

按 `review-adjudication` 裁决，索引带 `triage_hint` 时即进入裁决。合并各家本轮发现、CI 失败和新安全告警，先完成整批定性再改代码，修复后运行相关测试与项目约定的 push 前检查。每次 push 都会重启 CI，同一 HEAD 上的事项攒成一批：先到的先定性、先修，等该 HEAD 的 required checks 结束、本轮必要审查到齐后一次 push。CI 根因已在主线修复时，同步主线并重新验证。

**读取。** 从 `is_new` 定位新正文，经 `query.sh ... details <id>...` 批量读取。脚本的标志字段是定位线索，不是裁决；标志与正文冲突时读全文。`query.sh ... history` / `unacked` 用于查漏，不是「未 ack 就必须修改」的队列。快照不含人类的 inline 回复：核实在案处置时，从 `repos/<owner>/<repo>/pulls/<pr>/comments` 按 `in_reply_to_id` 关联，顶层说明从 `repos/<owner>/<repo>/issues/<pr>/comments` 读取。

**写回。** 每条发现的处置都要在案。缺陷以修复在案，机器人会按新 HEAD 自行确认；其余在原 inline 线程回复定性与依据，没有 inline id 的在 PR 顶层回复并注明来源 id。同根因的多条发现可引用同一处置结论。各家的反馈渠道见其 reference。`gh` 偶尔截断输出仍返回 0：写回 PR 正文等远端内容前，确认读到的是完整原文。

**分级修复。** 定性与回复始终由你完成。纯机械或显而易见的局部小修（拼写、补 import、简单测试或文案）直接改；涉及根因排查、跨文件联动、复杂 CI 失败或复杂冲突的，按 `model-routing` 的 `debug-fix` 委派一个干净上下文的子代理在当前 checkout 修改，委派消息给出已确认的现象、证据与契约边界（有根因假设时附上）。子代理只改源码、跑相关测试，把改动留作未提交交回；你验收 diff 的连贯性与边界后，统一检查、提交并 push，保持分支历史只有一个写者。不能启动子代理时自己修。

**记轮。** 每处置完一批用 `round.sh ... mark` 记一轮，包括全部以回复结案、没有 push 的批次；`--pushback` 计入以回复结案的发现数。单纯的 CI 修复、同步主线和发送触发命令不计轮。

## 完成条件

宣布收敛前，确认当前 HEAD 同时满足：

- **覆盖有效**：每个主审都按其 reference 覆盖了当前变更；有覆盖缺口时按 reference 的补救规则处理并在汇报中列明。故障停用单独报告，不记作通过。
- **发现已处置**：本循环的每条实质发现（历史 inline、review body、summary）都已定性；缺陷已修复，其余已在案回复，没有未裁决的重要风险。
- **检查通过**：相关测试、项目约定的检查与当前 HEAD 的 required checks 通过；启用 CodeQL 时满足其安全门槛。`checks_failing` 为空不代表所有检查已完成。

终核时重新 poll，对每个已启用的审查机器人查一次 `query.sh ... unacked <login[bot]>`，用 `history` / `details` 补齐未核对的正文。遗漏与否以实际修复和 PR 回复为准，不看机器人的 ack 数量。终核期间 HEAD 改变时按新 HEAD 重新核对。

## 故障

必要的审查或分析结果拿不到时，附受影响的机器人与 HEAD、原始错误和建议处置，暂停交委派方决定。故障造成的未审，与已审后机器人仍有异议是两回事；后者按完成条件处理。需要交接的故障：

- 必要结果超过 30 分钟未到；合法沿用的审查不算缺失。
- `POLL_ERROR` / `QUERY_ERROR` / `WAIT_ERROR`，或认证、权限失败。保留原始错误，空数据不等于没有问题。
- 各家 reference 列出的专属故障。

`wait.sh` 以 `reviewer_notice` 或 `WAIT_TIMEOUT` 返回时，先重新 poll 确认仍缺结果，再按上文交接。只有机器人回复或官方通知明确证实 App 未接入、需要连接账号或服务已停止时，才能把该家标为本 PR 不参审；无响应和一般报错不算。覆盖降级要写明原因与未审范围，不写成「该家通过」。

## 预算与交接

默认评估点 **3**、硬停 **6**，委派方可覆盖（接力时写成 `评估点/硬停`，如 `2/3`）。账本用 `round.sh ... show` 恢复，接力沿用累计轮数。到评估点时，只有在往复或扩大范围时才向委派方汇报。

达到硬停后只等最后一批的必要复审并终核：满足完成条件即退出，否则停止并交接未决事项。预算耗尽不等于质量通过。

按 `escalation` 需要找用户的事项及时交委派方；reviewer 之间的冲突与其余分歧先核验证据，再自行判断。退出时报告最终 HEAD、轮数、验证结果、关键修复、不修改的依据和未决事项。超出范围的线索附依据并区分事实与猜测：委派方是上层流程时作为 follow-up 交给它，否则按 `escalation`「不找用户的事项」分流。退出前按 `lessons` 自查。
