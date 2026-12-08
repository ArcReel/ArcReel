---
paths:
  - "**"
---

# 通用

### 防御只针对常规可达的场景

防御代码只覆盖正常产品与 Agent 流程、受支持部署形态（含并发与优雅停机重启）及可预期的外部失败（网络、供应商报错与限流、磁盘满）。强杀、断电、手改项目文件等非常规路径不堆防御分支（单边界无分支根源保证如原子写 `fsync` 除外）；审查意见以此驳回时写明其依赖的非常规条件。

### 工具报出的问题改代码；豁免只给确认过的工具误报

闸门（lint、类型、依赖与审计脚本）报错时修代码，仅确认为误报时豁免（行内格式由 `SUPPRESSION-REASON` 守护，审查核验理由实质成立）。无行内语法时精确登记并附理由：actionlint 入 `.github/actionlint.yaml`，deptry 入 `[tool.deptry.per_rule_ignores]`，ESLint 经 `files` override；`import-linter` 的 `ignore_imports` 只减不增，新增须先立 ADR。

### 功能变更同步评估多语文档与 Agent 能力面

改动创作类型、生成模式、供应商/媒体能力、部署、备份、迁移或公开接口时，同 PR 更新中英文用户文档（见[随改动同步多语文档](../agents/domain.md#随改动同步多语文档)）及外部接入文档（[安装指南](../../public/agent-installation-guide.md)）。

改动项目级创作能力时同步评估三处：(1) 按 Agent 契约扩展 `server/agent_toolset/`（复用共享服务，不 1:1 复制 REST）；(2) 更新 `get_workflow_plan` 的步骤、准入与 `next_action`；(3) 更新 `agent_runtime_profile/.agents/skills/`。[ADR 0134](../adr/0134-agent-capability-boundary-and-four-layer-harness.md) 划归 Web 与管理面的能力，或在 PR 注明理由与跟进安排的除外。

### 单一事实源：能力口径、共享契约与上下文默认值同步全部读写点

- **能力口径变更**：改动某个能力维度的来源或处理口径时，同步更新载荷构造、执行闸门、试生成、费用预估（内置与自定义）与结算的全部读点；留旧口径须写明理由与跟进 issue。
- **共享格式与上下文默认值**：跨层格式与取值范围共用同一常量、类型或解析函数（否则 PR 列明全部读写点并补往返测试）；依赖供应商、模型或类型的默认值（如音色、分辨率）从当前生效上下文取值并校验，不回退全局固定值。
