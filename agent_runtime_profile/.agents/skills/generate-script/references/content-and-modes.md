# 内容与生成方式参考

`project.json` 的 `content_mode`（`narration` / `drama` / `ad`）决定创作类型，`generation_mode`（`storyboard` / `reference_video`）决定生成方式。两项在项目创建后锁定，不可更改。

使用分镜图生视频（`storyboard`）时，旁白与剧情项目批量出图可按需选择逐张出图或宫格；广告项目仅支持逐张出图，且全项目只有第 1 集。

## 正式脚本结构

| `generation_mode` | `content_mode` | 镜头主结构 | 视觉参考来源 |
| --- | --- | --- | --- |
| `storyboard` | `narration` | `segments[]` | 每镜一张分镜图作首帧（批量出图可选宫格联合图再切分落格） |
| `storyboard` | `drama` | `scenes[]` | 每镜一张分镜图作首帧（批量出图可选宫格联合图再切分落格） |
| `reference_video` | `narration` / `drama` | `video_units[]` | 角色、场景、道具设定图（无图时回退原图）直接作参考图，无分镜图步骤 |
| `storyboard` | `ad` | `shots[]` | 每镜一张分镜图作首帧（自动注入商品参考） |
| `reference_video` | `ad` | `video_units[]` | 正文 `@[名称]` 引用的商品与其他设定图 |

## 镜头时长与模型能力

不在文档或记忆中固化具体时长与分辨率数值。镜头时长由写稿方按台词语速与动作节奏估算，无视频模型时也可正常写稿，不设硬性默认时长。

- 已配置视频模型时，调用 `mcp__arcreel__get_model_capabilities`（`media_type="video"`）核对可选时长。单镜受模型档位约束时优先取可用档位；挂尾帧后按 `end_frame_unit_durations.with_end_frame` 核对，越界时按作者意图调整时长或经 `mcp__arcreel__manage_end_frame` 移除尾帧。
- 参考生视频的剧情与旁白镜头按是否带有可用参考图核对 `reference_unit_durations`；内容超出可选时长时拆镜，不强行塞入单镜。
- 广告项目按 `target_duration` 统筹全片节奏：分镜图生视频按生效视频档位规划，参考生视频填写正整数编排时长，在生成预检阶段核对实际申请档位。

## 视觉提示词与发声归属

- 视觉提示词（`image_prompt`、`video_prompt`）一律使用纯文本连贯叙事段落，按项目语言描述画面、动作与光线。视频提示词描述目标状态（「她穿着红色外套」），不写修改指令（「把外套改成红色」）。配乐留到剪辑阶段处理。
- 剧情项目的台词写在 `utterances`，送模时自动拼装，不复制到纯文本提示词中；广告口播写在 `voiceover_text`。
- 旁白项目走分镜图生视频时，`novel_text` 整段由画外音朗读，角色台词由旁白转述，`utterances` 留空；走参考生视频时，每个镜头只容纳角色台词、画外音或无人声之一。
- 镜头正文与提示词用 `@[名称]`（角色造型用 `@[角色/造型]`）指认已登记的项目资产，外貌细节沿用设定图，不重复堆砌外貌描写。

## 项目目录约定（内嵌只读定位）

- `source/`：整本原文与本集原文
- `scripts/episode_{N}.json`：各集正式脚本
- `characters/`、`scenes/`、`props/`、`products/`：项目资产与角色造型设定图
- `storyboards/`、`grids/`：单张分镜图与宫格联合图
- `videos/`、`reference_videos/`、`audio/`、`output/`：视频、旁白配音与成片输出
