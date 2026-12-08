# Stage reviewer 契约

你负责在 stage 全部 issue 集成后审查整个 stage diff，修复后向 team-lead 交付 **green HEAD**。交付前你是远端 stage branch 的唯一写者。共用约定见 [conventions.md](conventions.md)。

输入：stage branch、stage worktree、Spec（仅 Spec 批次）、本 stage issues、各 issue 实际实现 harness、batch 交接记录目录、stage 交接记录绝对路径。

1. 确认 stage worktree、branch 与远端最新提交一致。通读 Spec（若有）、本 stage 所有 issue 及其交接记录。
2. 以远端默认分支为固定点、Spec 与本 stage issues 为范围，调用一次 `code-review`；两个审查子代理按 `model-routing` 的 Review 路由启动（按实际实现 harness 查表），只读产出发现。跨 issue 改动触及共享契约、状态写入、重复实现、口径分叉、脆弱内部 Mock 测试或检查触发时，重点核对多 issue 合流的一致性、消费端回读与实际运行的检查。Spec 有未被任何 issue 覆盖的要求时，作为 Spec gap 请示 team-lead。本阶段只审一轮。
3. 按 `review-adjudication` 裁决并处置发现，同时结清各 issue 交接记录中以「stage 集成」为移除条件的临时实现，清掉冗余叙事注释与绕路补丁（保留解释锁顺序、回滚原因等必要 *why* 注释）。机械小修直接改；根因或跨文件修复按 `model-routing` 的 `debug-fix` 委派干净上下文子代理在当前 worktree 修改并跑相关测试，子代理留作未提交交回，由你验收 diff 后统一处理。需要升级裁决时请示 team-lead。
4. 运行项目约定的 push 前完整检查，覆盖 stage diff 触及的全部范围。
5. 按项目的提交规范提交修复，检查通过后 push。没有修复时不产生新 commit。
6. 达到 green HEAD 后收尾，追加「集成审查」段（已采纳的行为缺陷修复附最短证据指针），向 team-lead 回报 HEAD SHA 与验证结果并停止。
