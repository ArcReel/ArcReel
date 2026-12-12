---
name: video-workflow
description: 编排 ArcReel 视频项目的端到端制作工作流（覆盖剧情演绎、旁白/解说、广告/短片）。当用户要求新建或继续项目、推进下一步、查看进度、拆集或走完制作流程时使用；仅执行单项资产、分镜或剪辑操作时直接用对应专项 skill。
---

# ArcReel 视频工作流

查进度或决定下一步时，调用 `mcp__arcreel__get_pending_items` 读取与工作台相同的待处理清单。按用户目标选择事项，用 `target` 定位对象，镜号只供显示。处理后重新读取清单。

只查进度时不做修改。用户只要分镜图时，缺视频不影响交付。若有多种创作方向，说明选择及费用差异。

## 宿主入口差异

本文档中的 `mcp__arcreel__<工具名>` 对应 ArcReel MCP 的 `<工具名>`，内嵌与外部宿主共享同一套工具契约与创作方法，差异仅在入口层：

| 宿主 | 项目参数与文件读取 | 长任务与等待 | 视觉审阅与重上下文 |
| --- | --- | --- | --- |
| **内嵌 ArcReel Agent** | 会话 cwd 已绑定项目根，调用工具省略 `project`，读项目文件可用 `Read` 或内容读取工具 | 生成类长任务异步返回 `generation_batch`，完成后由服务端自动唤醒会话交付终态结果 | 批量审图/审片调用 `delegate_task(role="review")` 派发只读子会话；长源文细读或大批量独立准备调用 `delegate_task(role="general")` 并只收回精简摘要 |
| **外部 MCP 宿主** | 无本地项目目录；先用 `list_projects` / `create_project` 确定项目，之后每次项目级调用显式传 `project` | 返回 `generation_batch` 时按 `poll_after_seconds` 轮询 `mcp__arcreel__get_generation_batch` 至 `done: true` | 按[审图细则](../generate-assets/references/image-review.md)与[审片细则](../edit-video/references/footage-review.md)直接调 `inspect_images` / `inspect_video_units`（或按宿主能力派发只读审阅子任务） |

工具描述标明只读、编辑、付费生成或删除覆盖。批次按其中最高风险处理，调用授权由宿主决定。需要选择创作方案时再提问。

## 按需读取参考

- 创作类型 × 生成模式、剧本结构、时长约束与提示词写法：[内容与生成模式参考](references/generation-modes.md)
- 目标选择语义、逐 ID 分账与四条独立状态轴：[生成结果契约](references/generation-results.md)
- 编辑项目/分集/源文、全媒体版本回滚、任务排障、回收站、全局库与供应商素材库：[项目数据与运营操作](references/project-operations.md)
- 广告/短片（`content_mode="ad"`）专属输入、脚本编写与商品保真：[广告/短片模式差异](references/ad-mode.md)

## 核对项目

调用 `mcp__arcreel__get_project_content`。按 `episodes[]` 中的播出顺序或标题定位用户指定的集，操作使用该条目的 `episode` 集 ID。读写脚本时由 `script_file` 取纯文件名。迁移失败时先排查失败文件，修复后用 `mcp__arcreel__retry_project_migration` 重试。

## 项目输入与分集（旁白 / 剧情）

广告/短片项目跳过本节，直接读[广告/短片模式差异](references/ad-mode.md)。

- **登记源文**：确认项目 `content_mode` 与 `generation_mode`（创建后锁定，不可更改）。通过 `mcp__arcreel__upload_source`（或在 Web 端）登记整本源文（`role="whole_source"`；剧情成品剧本传 `source_kind="screenplay"`）或用户已拆好的单集原文（`role="episode"`，逐集原样登记，不参与分集规划）。新建集、调播出顺序、建空白脚本或删除集使用 `mcp__arcreel__manage_episode`。
- **`reset_episode_planning`**：调用 `mcp__arcreel__reset_episode_planning`（无 `episode_id` 为全量重置；若波及已消费集，展示影响清单并获用户明确确认后加 `confirm_consumed: true` 重试）。
- **`plan_episodes`**：服务端按 `whole_source_files` 顺序分批切分，主 Agent 不把整本小说原文读入主上下文。
  1. 分集规划使用项目的 `source_language`，未设置时使用原文语言。用户要求更改项目语言时，通过 `mcp__arcreel__patch_project` 更新后再规划。`episode_target_units` 优先决定每集体量，未设置时 `plan_episodes` 才用 `episode_target_duration` 折算（两者皆缺省也可直接规划）。
  2. 调用 `mcp__arcreel__plan_episodes`；若用户给出分集要求，将原文传入 `instructions`（不持久化，多批规划时每批均须带上）。
  3. 批级审阅：向用户展示每集的标题、钩子与首尾原文；若需调整，以播出顺序最早受影响集的集 ID 调用 `mcp__arcreel__reset_episode_planning`，全局偏好先经 `mcp__arcreel__patch_project` 写入，再重新规划（全自主授权时可跳过逐批审阅）。

## 按待处理事项选择工具

- 按 [generate-script](../generate-script/SKILL.md) 新建空稿或修改已有正式脚本。无需配置视频模型即可写作。
- 资产图可用 `mcp__arcreel__get_asset_sheet_status` 查看，按 [generate-assets](../generate-assets/SKILL.md) 补图与审图。空资产分类是合法状态。
- 分镜图生视频项目按 [generate-storyboard](../generate-storyboard/SKILL.md) 生成与检查分镜图或宫格。参考生视频项目直接核对引用素材。
- 生成视频前按 [generate-video](../generate-video/SKILL.md) 用 `mcp__arcreel__preview_video_generation` 核对目标、时长和费用，再用 `mcp__arcreel__submit_video_generation` 提交。按[生成结果契约](references/generation-results.md) 分别报告成功、失败、阻断与跳过的条目。
- 旁白配音见 [generate-narration-audio](../generate-narration-audio/SKILL.md)。需要剪辑时可用 `mcp__arcreel__create_timeline` 从脚本创建时间线，按 [edit-video](../edit-video/SKILL.md) 审片、剪辑与导出。
