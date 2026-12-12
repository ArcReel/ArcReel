# 内容与生成模式参考

`project.json` 的 `content_mode`（`narration` / `drama` / `ad`）决定创作类型，`generation_mode`（`storyboard` / `reference_video`）决定生成模式。两项在项目创建后锁定，不可更改、单集不可覆盖。

`grid_storyboard` 只是 `storyboard` 模式下分镜图的装配方式开关（单图 vs 多宫格联合图），不是第三种生成模式；旁白/解说与剧情演绎项目可经 `mcp__arcreel__patch_project({"settings": {"grid_storyboard": true|false}})` 或 Web 设置页切换（广告/短片项目不开放宫格装配）。

## 正式脚本结构

| `generation_mode` | `content_mode` | 数据主结构 | 视觉参考来源 |
| --- | --- | --- | --- |
| `storyboard` | `narration` | `segments[]` | 每分镜一张分镜图作起始帧（`grid_storyboard=true` 时为宫格切块） |
| `storyboard` | `drama` | `scenes[]` | 每分镜一张分镜图作起始帧（`grid_storyboard=true` 时为宫格切块） |
| `reference_video` | `narration` / `drama` | `video_units[]` | 角色 / 场景 / 道具资产图（无图时用原图）直接作为 `reference_images` |
| `storyboard` | `ad` | `shots[]` | 每分镜一张分镜图作起始帧（含商品参考注入） |
| `reference_video` | `ad` | `video_units[]` | 正文 `@[名称]` 引用的商品与其他资产图 |

## 规格与时长约束

不要在文档或记忆中固化具体时长与分辨率数值；提交生成前通过 `mcp__arcreel__get_model_capabilities` 查询当前生效能力。

- **单分镜时长（含宫格）**：取 `get_model_capabilities(media_type="video")` 的 `video.duration_constraints.allowed`，优先 `default_duration`（`duration_endpoint_fixed=true` 时档位可为空，由服务端决定）。挂尾帧后按 `end_frame_unit_durations.with_end_frame` 核对，越界时按用户意图改时长或经 `mcp__arcreel__manage_end_frame(action="remove")` 移除尾帧。
- **单集目标体量与目标时长（非广告项目）**：`episode_target_units` 优先决定分集每集体量；未显式设置 `episode_target_units` 时，`plan_episodes` 才按 `episode_target_duration` 经口播语速折算每集源文体量。两者均为软目标。
- **参考生视频单单元时长（旁白/剧情）**：按该单元是否有可用参考图取 `video.reference_unit_durations.with_references` 或 `.without_references`；已有正式单元以服务端判定的 `reference_unit_durations.units[unit_id]` 为准（登记了资产但缺图的引用不算带图，并在 `problems` / `unavailable_references` 说明）。内容装不下档位时重拆单元，不违约时长。
- **广告/短片时长**：分镜图生视频按生效分镜档位规划；参考生视频填正整数编排时长，生成预检再投影为供应商申请档位。

## 提示词写法

- 按项目语言规范以连贯叙事段落描述画面、动作与声音。视频提示词描述目标状态（「她穿着红色外套」），不写编辑或延长指令（「把外套改成红色」）。
- 分镜的 `image_prompt` 和 `video_prompt` 只写纯文本画面和动作。角色台词写在 `utterances`，预览和送模时自动加入，勿复制进正文。广告口播写在 `voiceover_text`。
- 旁白/解说分镜图生视频中，`novel_text` 整段由画外音朗读，角色台词也由旁白转述，`utterances` 留空；参考生视频每个单元仅容纳角色发声、无归属旁白或无人声之一。
- 剧本与参考生视频正文用 `@[名称]`（衍生形态 `@[角色/衍生]`）指认已登记资产，外貌与细节沿用资产图。视频提示词不重复生成端避免项；配乐在剪辑阶段处理。

## 项目目录约定（内嵌只读定位参考）

- `source/`：源文文件（经 `upload_source` / `edit_source_text` 管理）
- `scripts/episode_{N}.json`：各集正式剧本
- `characters/`、`scenes/`、`props/`、`products/`：资产与衍生图
- `storyboards/`、`grids/`：单张分镜图与宫格联合图
- `videos/`、`reference_videos/`、`audio/`、`output/`：视频、旁白音频与成片输出
