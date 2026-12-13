---
name: manage-project
description: 项目创作配置、分集生命周期、资产与角色衍生整理、本地全局资产库复用、全媒体版本回滚、任务/费用排障与四类模型能力查询。需要改项目设置、增删移集、重命名/合并/删除资产或衍生、查能力或查费用任务时使用。
user-invocable: false
---

# 项目管理与创作配置

集中说明跨阶段的项目元数据、分集、资产、版本、任务/费用与模型能力工具；数据安全与回收站边界见[项目数据与运营操作](../video-workflow/references/project-operations.md)。

## 1. 修改项目配置、资产与概述（`patch_project`）

`mcp__arcreel__patch_project` 采用**三选一**形态（`table`+`entries`、`settings`、`overview` 不可混传），严禁直接改写 `project.json`：

- **资产 upsert（`table` + `entries`）**：`table` 取 `characters` / `scenes` / `props` / `products`，按名称合并字段（修订已有描述须由用户明确意图驱动；`aliases` 只供规划认人，不进引用）。角色 `derivatives` 按衍生名合并，只写相对本体的 `description`。
- **项目概述（`overview`）**：支持 `synopsis` / `genre` / `theme` / `world_setting`（merge 语义，修订须用户明确意图驱动）。
- **创作与模型设置（`settings`）**：与 Web `PATCH /api/v1/projects/{name}` 共享同一参数校验，支持：
  - 广告简报按[本集原文](../video-workflow/references/project-operations.md)读写。
  - 基础创作：`title`、`style`、`style_template_id`、`clear_style_image`、`aspect_ratio`、`default_duration`、`target_duration`（仅广告）、`grid_storyboard`（仅非广告 storyboard 项目，切换不影响旧分镜图）、`video_generate_audio`、`speech_rate_units_per_second`、`source_language`（`zh` / `en` / `vi`）。
  - 分集体量与时长（仅非广告）：`episode_target_units` 优先决定每集体量，未设置时 `plan_episodes` 才按 `episode_target_duration`（10–600 秒软目标）经口播语速折算。
  - 配音与声线：`narration_delivery`（`use_tts` / `post_production`）、`audio_backend`（`null` 恢复跟随全局）、`narration_voice`、`narration_speed`、`character_voice_binding`（`prompt` / `reference_audio`）。
  - 模型与推理覆盖：9 个媒体 `*_backend` / `*_provider_*`、`text_reasoning_effort_simple`、`text_reasoning_effort_complex`、`model_settings`。
- **不可变字段**：`content_mode` 与 `generation_mode` 在项目创建后永久锁定，无法修改。

## 2. 分集生命周期（`manage_episode` / `patch_episode_meta`）

- `mcp__arcreel__manage_episode`：
  - `action="create"`：新建集（可带 `title` / `hook` / `source_text` / `source_kind` / `after`）。
  - `action="move"`：调整播出顺序（`after: null` 移至最前；切出集遵守 `cut_order_locked`）。
  - `action="start_blank_script"`：为无正式脚本的集建空白正式脚本（已有正式脚本报 `blank_script_formal_exists`）。
  - `action="delete"`：两步确认删集移入回收站——先省略 `revision` 预览并向用户展示 `impact.text`，获确认后再传 `impact.revision` 执行（有在途任务时拒绝）。
- `mcp__arcreel__patch_episode_meta`：修改单集标题 `title` 并自动同步至 `project.json`。

## 3. 资产、角色衍生与本地全局资产库

| 操作 | 工具 |
| --- | --- |
| 级联重命名资产本体 | `mcp__arcreel__rename_asset`（同步更新资产表、全部剧本/规划引用及关联文件与版本史） |
| 合并重复登记资产 | `mcp__arcreel__merge_asset`（先 `dry_run: true` 展示按集影响与不保留内容，获同意后执行；`as_derivative: true` 可将角色并为衍生） |
| 列出 / 级联重命名角色衍生 | `mcp__arcreel__list_character_derivatives`、`mcp__arcreel__rename_character_derivative` |
| 删除资产或角色衍生（进回收站） | `mcp__arcreel__delete_asset`（建议先 `dry_run: true` 预览按集引用影响） |
| 查全项目资产图状态 / 预览提示词 | `mcp__arcreel__get_asset_sheet_status`、`mcp__arcreel__get_prompt_preview` |
| 本地全局资产库跨项目复用 | `mcp__arcreel__list_global_assets`、`mcp__arcreel__apply_global_assets`、`mcp__arcreel__save_asset_to_global_library`（仅本地复用，绝不触发供应商上传） |

供应商素材库操作（`query_provider_assets`、`recheck_provider_asset_link`、`upload_to_provider_asset_library`、`select_provider_library_asset`、`release_provider_asset_link`）规则见[项目数据与运营操作](../video-workflow/references/project-operations.md#供应商素材库)。

## 4. 全媒体版本、任务控制与项目费用

- **版本回滚**：`mcp__arcreel__list_resource_versions` 与 `mcp__arcreel__restore_resource_version` 覆盖全部 9 类资源（`video` / `character` / `scene` / `prop` / `product` / `character_derivative` / `storyboard` / `grid` / `narration_audio`）。
- **任务与续取**：`mcp__arcreel__list_active_tasks` 查项目在途任务；`mcp__arcreel__cancel_task` 取消归属本项目的单个排队任务（运行中不可取消，严禁跨项目传 `task_id`）；`mcp__arcreel__retry_task_download` 接续 `artifact_download_failed` 下载。
- **费用查询**：用 `mcp__arcreel__estimate_generation` 估算本次操作。用 `mcp__arcreel__get_project_cost` 查当前项目用量汇总，传 `view="usage"` 分页查调用明细。

## 5. 查询四类模型能力（`get_model_capabilities`）

调用 `mcp__arcreel__get_model_capabilities`（可传 `media_type`: `"image"` / `"video"` / `"grid"` / `"audio"`，省略返回全部）：

- **图像（`image`）**：查 `t2i` / `i2i` 参考图上限 `max_reference_images`。
- **视频（`video`）**：查 `supported_durations`、`duration_constraints`、`end_frame_unit_durations`、`reference_unit_durations` 与 `max_reference_audio_count`（当 `voice_consistency == "native"`、`requested_generate_audio == true` 且上限 `> 0` 时，参考生视频每单元按角色本体去重的说话人数不得超过该上限）。具体选档与固定时长规则见[内容与生成模式参考](../video-workflow/references/generation-modes.md#规格与时长约束)。
- **宫格（`grid`）**：查 `large_grid_allowed`、`max_cell_count`（传 `episode` + `script` 同步返回各分组 `reference_inputs`）。
- **音频（`audio`）**：查 `configured`、`provider_id`、`model`、`capabilities`、`voices` 及项目当前旁白 TTS 设置。
