---
status: accepted
---

# 视频样片与一键转高清正片统一机制

可灵 Kling 4.5、阿里云百炼可灵与火山方舟 Seedance 等视频模型陆续提供低分辨率样片（Draft）与基于样片引用 ID 一键转高清正片的两阶段工作流。ArcReel 为跨厂商样片建立统一的版本元数据、能力求值、分档计价、续跑与交互契约，不在单个供应商通道内硬编码私有流程。

## 能力声明与两侧求值

模型目录的 `VideoFacts` 新增可选的 `draft`（`VideoDraftFacts`），描述模型支持的样片分辨率、转正片目标分辨率与文档默认有效小时数。调用端点的 `Endpoint` 新增可选的 `draft`（`DraftProtocol`），描述通道的样片触发方式（`flag` 表示显式样片开关，如 Seedance 的 `draft: true`；`resolution` 表示分辨率即样片，如可灵 4.5 的 `480p`）、是否已实现转正片协议、通道允许分辨率与默认有效期兜底。

生效能力严格按[请求能力规则](0015-request-capabilities.md)两侧求值。调用端点未声明 `DraftProtocol` 时，无论模型条目或能力覆盖如何声明，生效结果均为不支持样片与转正片。`trigger="flag"` 时，常规请求选用低分辨率只产出普通正片，不生成可升级样片；`trigger="resolution"` 且所选分辨率命中样片分辨率时，通道自动采集样片引用并标记为样片，避免浪费上游样片 ID。

## 版本元数据、有效期与选中语义

视频版本的角色与溯源以可选结构化字段 `video_stage` 保存在项目 `versions/history.sqlite3` 的版本记录中。旧版本缺省视为 `role="final"`，不改变项目结构版本，导出、导入与回收站按原样保留。

样片版本（`role="draft"`）保存不可变的 `draft_ref`，记录厂商样片引用 ID（`provider_draft_id`，不一定等于任务号）、`provider_id`、`endpoint_key`、`provider_model_id`、`backend_model_id`、`submitted_base_url`、生效凭证的不可逆哈希指纹（不含明文密钥，满足[备份](0023-portable-projects.md)与[凭证隔离](0027-agent-host-trust.md)）、锁定的样片参数与有效截止时间 `expires_at`（优先采用厂商响应，其次由完成时间加契约 TTL 推导）。

发起转正片前与执行前均校验目标版本角色、归属端点与模型一致性、凭证指纹一致性与有效期。已过期、归属不匹配或上游返回样片失效时立即拦截并引导重新生成，上游确认失效后在 `draft_ref` 上记录失效标记，避免重复扣费。

转正片产出的高清成片保存为该镜头的新版本（`role="final"`，`upgraded_from` 指向源样片版本号、内容版本 ID 与目标分辨率），保留原样片可回溯，继承原样片的 `artifact_video_currency` 与 `execution_generate_audio`，并遵守既有[版本选中与 `manual_selection_at` 保护](0012-artifact-selection-and-currency.md)。

## 队列、续跑、计费与协同

转正片复用目标镜头的视频任务类型（`video` 或 `reference_video`），在负载中标注 `video_operation="draft_upgrade"` 并在执行入口分发至独立执行器。由此直接复用数据库唯一索引 `idx_tasks_dedupe_active` 保证同一镜头不能同时执行常规生成与转正片，同源同分辨率按[在途去重](0010-generation-batch-receipts.md)返回既有任务，其余并发冲突明确拒绝。

提交转正片前落盘 `DraftUpgradeSubmissionCheckpoint`（断点版本 8，兼容读取历史版本），中断重启后按[恢复规则](0011-generation-recovery.md)仅凭 `provider_job_id` 与 `submitted_base_url` 轮询取件，不重提扣费。

样片生成与样片转正片各自创建独立的 `ApiCall` 记录，按[用量与估算规则](0016-usage-and-api-estimates.md)独立计量与估价。目录选择维度新增视频专属的封闭维度 `video_stage`（`direct`、`draft`、`draft_upgrade`）。仅当同分辨率下样片或转正片单价不同于常规直出时才在价目表中引入该维度；仅靠分辨率即可区分单价的模型继续只使用 `resolution`，保持旧版实例价目表可读。缺失对应档位单价时保持价格未知，不按 `0` 计算。

内嵌 Agent 与外部 `/mcp` 通过 `list_resource_versions` 读取样片状态与剩余有效期（不暴露原始 `provider_draft_id` 与凭证指纹），通过 `estimate_generation`（只读）与 `submit_generation`（[付费生成风险](0019-tool-risk-and-authorization.md)）以 `(unit_id, source_version)` 发起生成样片或转正片，由服务端解析受信任的厂商引用。样片与转正片成片均进入[后台媒体评估](0029-dedicated-decision-media-evaluation.md)，支持先评估样片再批量转高清的工作流。

## Considered Options

- 为转正片新增独立的 `task_type="video_upgrade"` 与跨任务类型唯一索引。这需要应用库迁移并改动十余处任务列表、SSE 与前端任务合并分支。复用视频任务类型并在执行入口立即分发至独立执行器，既保持数据库原子互斥又隔离执行逻辑。
- 在 `VideoGenerationRequest` 中叠加可选的 `draft_id` 字段。该请求结构必带提示词与多类素材槽位，容易在组装期误发冲突参数。独立的 `VideoDraftUpgradeRequest` 在类型层面杜绝误传。
- 向前端与 Agent 暴露 `provider_draft_id` 并在转正片请求中回传。这会扩大外部输入攻击面并允许跨镜头误传。调用方只指定镜头与版本号，由服务端从项目版本库解析引用与归属。
