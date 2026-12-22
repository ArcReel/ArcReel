---
name: manage-project
description: 查看项目待处理清单、管理项目设置与故事设定、分集生命周期、资产与角色造型整理、全媒体版本回滚、任务与费用排障、回收站恢复与模型能力查询。当用户要查看进度或下一步、新建或切换项目（外部宿主）、改配置、增删移集、重命名或合并资产、查费用或恢复回收站时使用。
---

# 项目管理与进度推进

跨阶段的进度核对、项目配置、分集、资产整理、版本回滚、任务与回收站操作集中在此。数据写入边界、回收站与供应商素材库细则见[项目运营与素材库](references/project-operations.md)。

## 查进度与按待处理清单推进

- 调用 `mcp__arcreel__get_project_context` 核对分集播出顺序、创作类型、生成方式、资产摘要和待处理清单。需要完整项目配置时传 `section="project"`、`detail="full"`。
- 只查进度时不修改项目数据。推进创作时按作者目标或清单中的 `target` 直接选用对应阶段技能（脚本 [generate-script](../generate-script/SKILL.md)、资产 [generate-assets](../generate-assets/SKILL.md)、分镜 [generate-storyboard](../generate-storyboard/SKILL.md)、剪辑 [edit-video](../edit-video/SKILL.md)），不强加固定顺序；存在多种创作方向时说明选择与费用差异。
- 迁移失败时先排查失败文件，修复后用 `mcp__arcreel__retry_project_migration` 重试。找回整个项目、已删文件或升级保留的副本时，按[找回对象](references/project-operations.md#找回对象)选择入口。

## 宿主入口差异

内嵌 ArcReel Agent 与外部 MCP 宿主共享同一套工具契约与创作技能，仅入口存在差异：

| 宿主 | 项目定位与文件读取 | 长任务与等待 | 视觉审阅与重上下文 |
| --- | --- | --- | --- |
| **内嵌 ArcReel Agent** | 会话 cwd 已绑定项目根，省略 `project` 参数；用引擎原生文件工具读取项目文本 | 异步返回 `generation_batch`，完成后服务端自动唤醒交付终态 | 按需用 `inspect_media` 查看媒体；长原文细读或独立准备调 `delegate_task(role="general")` 只收回精简摘要 |
| **外部 MCP 宿主** | 无本地项目目录；先调 `list_projects` 或 `create_project` 确定项目，后续项目级调用显式传 `project`，只读文本用 `list_project_files` 与 `read_project_file` | 按 `poll_after_seconds` 轮询 `mcp__arcreel__get_generation_status` 至 `done: true` | 按[审图细则](../generate-assets/references/image-review.md)与[审片细则](../edit-video/references/footage-review.md)按需调用 `inspect_media` |

## 素材与自由生成

用 `mcp__arcreel__list_materials` 分页查当前项目、全局库（`global`）或只读来源（`project_sources`）。用 `mcp__arcreel__manage_material` 采用全局素材、另存独立副本、保存正式目标版本、应用到目标或调整项目素材名称与收藏。
内嵌会话用 `mcp__arcreel__import_material` 传项目内 `local_path`。外部宿主用相同 Bearer 凭证向 `POST /api/v1/projects/{project_name}/materials/upload-ticket` 上传 multipart 字段 `file`，十分钟内传一次性 `upload_ticket`。
自由创作时用 `mcp__arcreel__estimate_generation` 传 `target="free_image"` 或 `"free_video"`、`prompt`、可选 `reference_inputs`、`count`（1 至 8）与模型参数。将报价中的 `submit_arguments` 作为参数调用 `mcp__arcreel__submit_generation`，产物进入当前项目素材库。重试同一请求时沿用 `client_request_id`。

## 项目设置与故事设定

调用 `mcp__arcreel__patch_project`（`settings` 与 `overview` 二选一，不可混传）：

- **故事设定（`overview`）**：更新梗概、题材、主题与世界观（`synopsis` / `genre` / `theme` / `world_setting`）。
- **创作与模型设置（`settings`）**：修改标题、画风、比例、广告目标总时长 `target_duration`、有声视频、编排语速、项目语言、分集体量目标、TTS 配音配置（`narration_delivery` / `audio_backend` / `narration_voice` / `narration_speed` / `character_voice_binding`）及项目级媒体模型覆盖。`content_mode` 与 `generation_mode` 创建后锁定不可修改。

用 `mcp__arcreel__upsert_project_assets` 传 `table` 和 `entries` 登记或更新角色（含角色造型 `derivatives`）、场景、道具、商品定义；修改已有描述须基于作者明确意图。

## 分集与资产整理

- **分集生命周期**：新建集、调整播出顺序、建空白正式脚本用 `mcp__arcreel__manage_episode`。删集用 `mcp__arcreel__delete_episode`，先省略 `revision` 预览影响，再带回 `impact.revision` 移入回收站；改集标题用 `mcp__arcreel__patch_episode_meta`。广告项目固定只有第 1 集。
- **资产与角色造型整理**：级联重命名用 `mcp__arcreel__rename_asset`；合并重复资产用 `mcp__arcreel__merge_asset`（先 `dry_run: true` 预览按集影响，角色可用 `as_derivative: true` 并为造型）；列出造型用 `mcp__arcreel__get_asset_sheet_status` 传 `derivatives_only=true`。改造型名时向 `mcp__arcreel__rename_asset` 传 `character_name`，改基础资产名时传 `table`；删除资产或造型进回收站用 `mcp__arcreel__delete_asset`（建议先 `dry_run: true` 预览引用影响）。

## 版本、任务、费用与模型能力

- **历史版本回滚**：`mcp__arcreel__list_resource_versions` 与 `mcp__arcreel__restore_resource_version` 覆盖全部 9 类版本化资源，切换 `current` 指向不收费、不重生成。
- **任务与续取**：`mcp__arcreel__get_generation_status` 省略 `batch_id` 查在途任务，传入时查指定批次；`mcp__arcreel__cancel_generation` 传 `task_id` 或 `batch_id` 取消排队任务（运行中不可取消）；下载失败走 `mcp__arcreel__retry_task_download` 接续取件。
- **费用估算与使用记录**：生成或补片前用 `mcp__arcreel__estimate_generation` 查可执行目标与估算金额；已结束调用汇总与明细查 `mcp__arcreel__get_project_cost`。
- **模型能力查询**：调用 `mcp__arcreel__get_model_capabilities`（可按 `image` / `video` / `grid` / `audio` 筛选）实时核对参考图上限、视频可选时长、宫格格数上限、角色参考音频数上限及可用 TTS 音色。
