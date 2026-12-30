# 文档维护

## 先找事实来源

| 要查什么 | 从哪里开始 |
| --- | --- |
| 领域概念、规范用词和易混概念 | [术语表](../../GLOSSARY.md)的相关章节 |
| 当前行为、配置默认值、输入限制 | 生产入口、配置声明、测试和界面词条 |
| 跨模块决策及其取舍 | [ADR](../adr/)中与任务相关的记录，按下方决策地图定位主题 |
| 供应商协议或限制 | [供应商](../api-docs/providers/README.md)与[调用端点](../api-docs/endpoints/README.md)索引中的官方资料 |
| 调研证据、验证边界和历史观察 | [研究索引](../research/README.md) |
| 开放议题、分流与探索记录 | [GitHub 议题](issue-tracker.md)与[分流标签](triage-labels.md) |
| 用户如何完成任务 | [文档站](../../website/docs/)对应指南。开发入口见[贡献指南](../../CONTRIBUTING.md) |

## 决策地图

以下记录描述 1.0 的架构决策。核对当前交付行为时，请同时查看对应的生产入口与测试。

| 领域 | 决策 |
| --- | --- |
| 项目写入与协作 | [0001 写入边界](../adr/0001-project-write-boundary.md)、[0002 本集原文](../adr/0002-episode-source-ownership.md)、[0003 增量写稿](../adr/0003-incremental-script-authoring.md)、[0004 镜号与写入冲突](../adr/0004-shot-identity-and-conflicts.md) |
| 镜头与资产 | [0005 镜头内容与生成方式](../adr/0005-shot-content-and-inputs.md)、[0006 资产引用、角色造型与场景变体](../adr/0006-asset-identity-and-looks.md) |
| 剪辑与交付 | [0007 首次装配与严格修订](../adr/0007-independent-timeline-revisions.md)、[0008 配音、字幕与时间安排](../adr/0008-shared-playback-schedule.md) |
| 生成与队列 | [0009 待处理清单与准入](../adr/0009-action-admission.md)、[0010 批次回执与在途去重](../adr/0010-generation-batch-receipts.md)、[0011 取消、重试与续跑](../adr/0011-generation-recovery.md)、[0012 版本选择与产物时效](../adr/0012-artifact-selection-and-currency.md)、[0030 视频样片与转正片](../adr/0030-video-draft-and-upgrade.md) |
| 供应商、模型与费用 | [0013 目录与供应商模型](../adr/0013-catalog-and-provider-models.md)、[0014 可分享的调用端点](../adr/0014-portable-endpoint-definitions.md)、[0015 模型选择与生效能力](../adr/0015-request-capabilities.md)、[0016 用量与费用估算](../adr/0016-usage-and-api-estimates.md)、[0029 决策模型与媒体评估](../adr/0029-dedicated-decision-media-evaluation.md) |
| Agent 运行时与权限 | [0017 引擎与会话绑定](../adr/0017-engine-and-session-binding.md)、[0018 投递与分支](../adr/0018-conversation-delivery.md)、[0019 风险类别与权限](../adr/0019-tool-risk-and-authorization.md)、[0020 创作技能与记忆](../adr/0020-portable-agent-context.md) |
| 素材与存储 | [0021 内容版本与回收](../adr/0021-material-retention.md)、[0022 供应商素材与入库](../adr/0022-provider-asset-scope.md) |
| 备份与升级 | [0023 项目备份与运行数据](../adr/0023-portable-projects.md)、[0024 删除与恢复](../adr/0024-additive-trash-restore.md)、[0025 升级与兼容](../adr/0025-project-upgrade-boundary.md) |
| 市场 | [0026 市场源与本地安装](../adr/0026-market-distribution.md) |
| 访问边界 | [0027 Agent 宿主与凭证](../adr/0027-agent-host-trust.md)、[0028 媒体、下载与外部取图](../adr/0028-media-access-boundaries.md) |

编写迁移步骤前另读[项目结构迁移](project-migrations.md)。

## 把内容写回负责的位置

- **术语表**定义 ArcReel 领域概念和规范名称。用一两句写清概念及关键区别。调整术语时核对用户界面、公开文档与创作 Agent 指令的用词。多份术语表只在存在独立领域语义时采用，以 `GLOSSARY-MAP.md` 指向各自的词表。
- **ADR**记难逆转、需要背景才能理解、涉及真实取舍的决定。同一主题直接更新当前记录，值得保留的旧方案放在 Considered Options。新增主题取下一个编号，在决策地图的对应领域加入链接，合并或删除时同步修正所有引用。临时实施步骤和进度由 Git 与议题记录。
- **规范与运行指令**只保留实际有效的约定，靠近执行入口。内嵌创作 Agent 指令属于产品运行时，迁移说明前先验证目标文件随 profile 分发且能被读到。
- **第三方 skill** 按 [skills-lock.json](../../skills-lock.json) 中的来源维护。ArcReel 特有约定写在仓库入口、规范或自有指令中。
- **研究**保留仍有复用价值的证据、出处和观察边界。写明时间或适用版本。落地后的当前行为回到对应的公开文档、约定或代码。
- **公开文档**按读者任务和 Diátaxis 模式组织。一个主题只有一个维护位置，其他入口通过链接指向该段，不把零散补丁追加到无关段落。面向用户的指南不写入无公开承诺的内部 REST API、类名、算法细节或「ArcReel X.Y.Z 将…」式发版措辞；每页必须提供准确的双语 `description` frontmatter。操作步骤按实际界面、命令、配置和权限验证。

## 随改动同步多语文档

中英文 README、贡献指南、文档站页面和站点文案随同一 PR 维护。以中文原文为准，对照对应译文更新新增、修改、移动和删除的内容。保持显式锚点、标识符、命令及配置示例一致，链接到读者当前语言的页面。贡献指南的中文站点副本由构建生成，编辑根目录的 [CONTRIBUTING.md](../../CONTRIBUTING.md)。

在仓库根目录执行：

```bash
node website/scripts/translation-lock.mjs status
node website/scripts/translation-lock.mjs record <已核对的源文路径>
node website/scripts/check-consistency.mjs --docs-only   # 仅改文档或译文锁时快检（零依赖，无需 website/node_modules）
pnpm --dir website check:docs                            # 等价快检（需已安装 website 依赖）
pnpm --dir website check                                 # 改站点文案或脚本时跑完整检查
```

`status` 列出异常及对应译文。逐对核对内容后，`record` 更新已确认的源文指纹。同时删除源文和译文时，从 `website/i18n/translation.lock.json` 删除对应源文的条目；移动对外公开路径时，在 [doc-pages.mjs](../../website/scripts/doc-pages.mjs) 的 `REDIRECTS` 登记兼容跳转。编辑站点文案时，用 `pnpm --dir website write-translations --locale en` 生成键，补齐[英文文案](../../website/i18n/en/)，运行 `node website/scripts/ui-messages.mjs` 检查。修改页面结构、链接或导航时，另跑 `pnpm --dir website build` 验证双语构建并生成双语 `llms.txt` 与逐页 `.md` 镜像。

## 盘点与清理

按主题从入口顺着引用一路读到当前事实来源；遇到冲突时核对代码、测试、有效 ADR 和一手资料，再改写负责该主题的页面。合并重复说明，删除失效步骤、无人消费的过程记录和可由现有资料还原的旧副本。删除、移动或改名时，检查站点路由、锚点、仓库入链、脚本和 Agent 是否仍消费该路径。验证一次真实的读者任务从入口能走到可执行的说明。
