# 文档维护

## 先找事实来源

| 要查什么 | 从哪里开始 |
| --- | --- |
| 领域概念、规范用词和易混概念 | [术语表](../../GLOSSARY.md)的相关章节 |
| 当前行为、配置默认值、输入限制 | 生产入口、配置声明、测试和界面词条 |
| 跨模块决策及其取舍 | [ADR](../adr/)中与任务相关的记录，注意一并查找同主题的后续决定，并核对适用范围 |
| 供应商协议或限制 | [供应商](../api-docs/providers/README.md)与[调用端点](../api-docs/endpoints/README.md)索引中的官方资料 |
| 调研证据、验证边界和历史观察 | [研究索引](../research/README.md) |
| 未交付需求和验收条款 | [GitHub 议题](issue-tracker.md)中的 Spec 与 ticket |
| 用户如何完成任务 | [文档站](../../website/docs/)对应指南。开发入口见[贡献指南](../../CONTRIBUTING.md) |

## 从任务定位关键决策

- 写入原文、脚本或剪辑 → [项目写入边界](../adr/0003-project-writes-through-arcreel.md)、[分集原文](../adr/0031-independent-episode-sources.md)、[集与镜号](../adr/0096-stable-episode-and-shot-identities.md)、[正式脚本与修订](../adr/0080-incremental-authoring-one-script.md)、[剪辑装配与修订](../adr/0090-timeline-assembly-and-strict-revisions.md)。
- 判断下一步与生成条件 → [待处理清单与生成准入](../adr/0091-admission-belongs-to-ai-actions-not-pipeline-position.md)、[生成方式](../adr/0055-generation-route-locked-at-creation.md)、[视觉提示词](../adr/0070-plain-text-visual-prompts.md)、[发声归属](../adr/0089-single-speech-owner-per-video-unit-narration-delivery-per-project.md)、[产物时效](../adr/0062-artifact-lifecycle-and-currency.md)。
- 选择模型与估算费用 → [供应商与估算口径](../adr/0138-provider-credentials-and-api-price-estimates.md)、[模型目录](../adr/0099-model-catalog-shared-entries-per-model.md)、[按用途选型](../adr/0054-media-model-capability-buckets.md)、[能力来源](../adr/0104-capability-sources-split-by-dimension.md)、[请求事实](../adr/0086-video-request-facts-evaluated-once.md)、[价目表](../adr/0100-price-table-meters-and-dimensions.md)。
- 提交、取消或接续生成 → [批量生成](../adr/0061-generation-batches-report-per-target.md)、[在途去重](../adr/0126-task-active-snapshot-and-asset-occupancy-guards.md)、[取消](../adr/0006-cancel-only-queued-tasks.md)、[中断恢复](../adr/0007-orphan-tasks-not-requeued-on-restart.md)、[提交与取件重试](../adr/0123-provider-submission-and-retrieval-retry-boundaries.md)、[保存与选中](../adr/0124-paid-versions-persist-before-current-selection.md)。
- 迁移或恢复项目 → [项目结构升级](../adr/0022-project-json-schema-versioned-startup-migration.md)、[历史内容留存](../adr/0098-backfill-keeps-existing-content-gaps-only-gate-generation.md)、[回收站](../adr/0107-deletion-goes-to-trash-restore-only-adds.md)、[项目归档](../adr/0119-archives-carry-content-not-storage-locators.md)。
- 管理素材与外部取图 → [存储与供应商关联](../adr/0108-material-storage-independent-of-provider-registration.md)、[素材库账号范围](../adr/0110-asset-library-binding-confirmed-by-credential-digest.md)、[入库](../adr/0111-asset-upload-job-and-link-share-one-record.md)、[远端保存](../adr/0116-remote-content-versions-saved-by-formal-commit-with-object-references.md)、[无版本媒体](../adr/0132-project-media-storage-locators-decoupled-from-version-history.md)、[外部取图](../adr/0131-external-image-url-supply-and-generation-url-inputs.md)。
- 修改 Agent 会话与工具 → [引擎与来源](../adr/0135-multi-agent-engine-runtime-and-connection-abstraction.md)、[排队消息](../adr/0028-session-actor-single-task-serialization.md)、[会话历史](../adr/0048-session-event-log-single-ui-read-source.md)、[工具契约](../adr/0087-agent-toolset-single-declaration.md)、[委派与评审](../adr/0134-single-level-delegation-and-read-only-review.md)、[记忆](../adr/0137-dual-scope-llm-wiki-agent-memory.md)。
- 核对授权和信任边界 → [风险类别与权限](../adr/0139-tool-risk-and-engine-authorization.md)、[外部 MCP](../adr/0065-remote-mcp-trusts-existing-api-keys.md)、[会话级回环 MCP](../adr/0136-session-loopback-mcp-and-evolvable-relay-boundary.md)、[会话绑定](../adr/0133-agent-session-config-and-credential-isolation.md)、[凭证隔离](../adr/0027-provider-secrets-banned-from-process-env.md)。

编写迁移步骤前另读[项目结构迁移](project-migrations.md)。

## 把内容写回负责的位置

- **术语表**定义 ArcReel 领域概念和规范名称。用一两句写清概念及关键区别。调整术语时核对用户界面、公开文档与创作 Agent 指令的用词。多份术语表只在存在独立领域语义时采用，以 `GLOSSARY-MAP.md` 指向各自的词表。
- **ADR**记难逆转、需要背景才能理解、涉及真实取舍的决定。对同一决策的局部修订融入负责该决策的记录，修正入链并删掉重复文件。需要保留独立取舍或解释历史数据时，标明适用范围和后续决定。临时实施步骤和进度由 Git 与议题记录。
- **规范与运行指令**只保留实际有效的约定，靠近执行入口。内嵌创作 Agent 指令属于产品运行时，迁移说明前先验证目标文件随 profile 分发且能被读到。
- **第三方 skill** 按 [skills-lock.json](../../skills-lock.json) 中的来源维护。ArcReel 特有约定写在仓库入口、规范或自有指令中。
- **研究**保留仍有复用价值的证据、出处和观察边界。写明时间或适用版本。落地后的当前行为回到对应的公开文档、约定或代码。
- **公开文档**按读者任务组织。一个主题有一个维护位置，其他入口链接到相关段落。操作步骤按实际界面、命令、配置和权限验证。

## 随改动同步多语文档

中英文 README、贡献指南、文档站页面和站点文案随同一 PR 维护。以中文原文为准，对照对应译文更新新增、修改、移动和删除的内容。保持显式锚点、标识符、命令及配置示例一致，链接到读者当前语言的页面。贡献指南的中文站点副本由构建生成，编辑根目录的 [CONTRIBUTING.md](../../CONTRIBUTING.md)。

在仓库根目录执行：

```bash
node website/scripts/translation-lock.mjs status
node website/scripts/translation-lock.mjs record <已核对的源文路径>
pnpm --dir website check
```

`status` 列出异常及对应译文。逐对核对内容后，`record` 更新已确认的源文指纹。同时删除源文和译文时，从 `website/i18n/translation.lock.json` 删除对应源文的条目。编辑站点文案时，用 `pnpm --dir website write-translations --locale en` 生成键，补齐[英文文案](../../website/i18n/en/)，运行 `node website/scripts/ui-messages.mjs` 检查。修改页面结构、链接或导航时，另跑 `pnpm --dir website build` 验证双语构建。

## 盘点与清理

按主题从入口顺着引用一路读到当前事实来源；遇到冲突时核对代码、测试、有效 ADR 和一手资料，再改写负责该主题的页面。合并重复说明，删除失效步骤、无人消费的过程记录和可由现有资料还原的旧副本。删除、移动或改名时，检查站点路由、锚点、仓库入链、脚本和 Agent 是否仍消费该路径。验证一次真实的读者任务从入口能走到可执行的说明。
