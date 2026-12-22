---
name: edit-video
description: 在剪辑时间线上审片挑版本、编排片段与转场、补齐旁白配音、校对字幕显示文字、配 BGM、回滚或管理时间线，以及导出成片或剪映草稿。当本集要剪辑、改字幕或音量、配乐、整理时间线或出片时使用。
---

# 剪辑、旁白配音与出片

一集的剪法记录在剪辑时间线上，预览、成片与剪映草稿共用服务端计算的统一时间安排，剪辑与出片全部经 `mcp__arcreel__*` 完成。开始前可用 `mcp__arcreel__get_project_context` 核对本集待处理事项。

## 按任务范围推进

按作者当前要求决定操作范围，不把全量媒体流程强加给局部修改：

- **局部修改或直接出片**（只改字幕显示文字、调音量、配 BGM、改名、回滚修订或直接导出）：先用 `mcp__arcreel__get_timeline` 确定目标时间线并读取当前修订，直接提交本次改动或进入「出片」，无需补齐 TTS，也无需走全量审片。
- **新建时间线或整集首剪**：调用 `mcp__arcreel__get_timeline`（`view="list"`，传目标集 ID）确认时间线；尚无时间线时调用 `mcp__arcreel__create_timeline` 完成首次装配（多条时间线未点名时取最近修改的一条，有歧义先确认）。TTS 旁白项目准备整集剪辑且 `issues` 含 `narration_missing` 时，可先按「旁白配音」补齐缺失旁白；按需挑版本、定切点。
- **剪辑判断**：
  - **结构**：取舍、重排或复用片段；大规模重构前用 `mcp__arcreel__create_timeline` 传源 `timeline`、新名称和可选 `revision` 留一份原版退路。
  - **看画面与定切点**：需要判断画面时直接调 `mcp__arcreel__inspect_media` 看联系表（`BLACK` / `FREEZE` 需看图辨别生成失败或刻意设计，`CUT` 为镜头切换点）。入出点贴着 `CUT` 切点帧或前一帧定；截去片头或片尾坏段时，坏段 `end` 作候选入点、`start` 作候选出点。
  - **衔接与声音**：按节奏或 `segment_break` 设转场（优先硬切、叠化、闪黑、闪白）；按需调原声音量、配 BGM 或处理旁白越界。
  - **视频版本**：同一镜头在全集所有剪法中共享当前选中的视频版本。换版后各片段保留原入出点与占时，新视频过短会标出剪辑缺口。仅一条时间线时可用 `mcp__arcreel__restore_resource_version`（`resource_type="video"`）直接切换；若本集还有其他时间线引用该镜头，先核对并告知影响，获作者同意后再切换并重读核对缺口。遇 `video_unreadable` 先核对版本号与还原条件，经授权切回可读版本补测时长并重读，仍不可读则保留原件告知作者。
- **提交与汇报**：将本轮调整合为一次 `mcp__arcreel__edit_timeline` 提交（附简短摘要）；遇 `revision_conflict` 整批未落盘，重读最新剪辑并核对节奏后再重新规划，不盲目换修订号重放。提交后按改动范围汇报结果；涉及问题定位或待作者决定的重生成、改写画外音时，按「一轮结束的交付」输出。

## 旁白配音

从脚本条目的画外音正文合成语音（与视频生成互不阻断）：

- 改配音模型或音色前先调 `mcp__arcreel__get_model_capabilities`（`media_type="audio"`）；补齐缺失旁白调 `mcp__arcreel__submit_generation`（`target="narration_audio"`、`episode_id`）（省略 `unit_ids` 只补缺，改音色、语速或文案后重合成则显式传 `unit_ids`）。版本回滚用 `mcp__arcreel__list_resource_versions` 与 `mcp__arcreel__restore_resource_version`（`resource_type="narration_audio"`）。
- 后期配音（`post_production`）不阻断视频生成与剪辑；若作者改用应用内 TTS，先经 `mcp__arcreel__patch_project` 切换 `narration_delivery` 为 `"use_tts"` 再生成。新配音完成后请作者在 Web 端试听确认。

## 按需检查片段

需要定位问题、比较版本或确定切点时，按[审片细则](references/footage-review.md)查看相关片段，说明依据和时间点。

## 一轮结束的交付

按需要包含以下三部分（无待决事项时不发勾选清单）：

1. **改动总结**：按片段编号说明改了什么、为什么改（含所选视频版本），列出剩余 blocking 与 warning 级 `issues` 及未能满足的要求。
2. **「跳到这里看」链接**：每条问题附一条 `/app/` 开头、不带域名的 Markdown 链接（项目名按路径段 URL 编码）：
   - 落在时间线片段上：`/app/studio/{项目名}/episodes/{集 ID}/edit?tl={剪辑时间线ID}&t={秒}`（`t = 片段 start + 问题时间点 − 片段入点`）。
   - 落在未进时间线的镜头上：`/app/studio/{项目名}/episodes/{集 ID}/shots?shot={镜头ID}&preview=video&t={秒}`（`t` 为该镜头视频自身时间）。
3. **勾选清单**：存在待决定事项时一次问完（内嵌宿主用 `AskUserQuestion` 多选 `multiSelect: true`，每类一题）：
   - **重新生成**：先用 `mcp__arcreel__estimate_generation` 预检（传 `target="videos"`、`episode_id`、`unit_ids`，`force: true`）。每项写明镜头、问题与时间点、是否改提示词、预计费用与档位变化，并附「全部重新生成」及合计费用。若其他剪法也引用这些镜头，说明换版后可能出现的剪辑缺口。`blocked` 镜头不进选项而在总结中说明缺口。
   - **改写画外音**：每项写明原文 → 改后文字与预计缩短秒数。

   选项过多时按场景合并并标明包含镜头与合计费用。

## 执行勾选项

作者勾选确认的项目直接执行，不重复追问：

- **重新生成**
  1. 记下每个选中镜头当前版本号；需改提示词先调 `mcp__arcreel__patch_episode_script`。
  2. 用一次 `mcp__arcreel__submit_generation` 提交全部选中项（复用预检的 `target="videos"`、`episode_id`、`unit_ids`、`force: true`，原样带预检 `confirmed_request_durations`）。若报价或档位有变则重新告知确认。
  3. 需要比较新旧版本时，按[审片细则](references/footage-review.md)查看相关镜头。
  4. 新版不如旧版时用 `mcp__arcreel__restore_resource_version`（`resource_type="video"`）切回旧版并重读时间线；按报告重设入出点并 `edit_timeline` 后交付。
- **改写画外音**：先 `mcp__arcreel__patch_episode_script` 改写画外音，再调 `mcp__arcreel__submit_generation`（`target="narration_audio"`、`episode_id`） 传 `unit_ids` 重合成对应配音。

## 旁白放不下时

`narration_overrun` 与 `narration_source_collision` 均为 warning，不阻断出片，分三级处理：

- **仅调时间线（直接做）**：放宽截取、单时间线场景下换视频版本（存在其他引用该镜头的时间线时先告知影响并获同意）、插同镜头额外片段、尾部定格延长、`place_narration` 改挂旁白、压低原声音量。
- **改写画外音（先确认）**：放入勾选清单按「执行勾选项」执行。
- **重新生成更长视频（先改镜头时长再确认）**：说明目标时长与预计费用，获同意后改时长并重生成。

## 改字幕显示文字与分割

字幕只是显示错字、断句或用词要调整时，用 `set_subtitle` 改这条时间线上一句字幕的显示文字，不改台词、不重新配音；台词本身要改时走 `patch_episode_script`。

- 从 `get_timeline(view="detail")` 的 `clips[].subtitles[]` 读取当前可见字幕的 `index`、`source`（原句）与 `text`（显示文字），提交 `set_subtitle` 只影响该片段上的这一句；`text: null` 恢复原句。原句变动或被裁掉时，`subtitle_overrides[].active` 为 `false`，原句恢复后保留的改字会自动重新生效。
- 分割片段用 `split`（`source_at` 从源素材开头计秒，两侧各留至少 0.1 秒），后半段沿用原片段的字幕改字；用 `insert` 复用镜头则从原句开始。

## 插入项目素材与混音

用 `get_timeline(view="materials")` 读取项目素材 ID、类型和时长，再向 `edit_timeline` 提交操作，时间单位为秒。

- 主轨用 `insert` 指定 `after` 和 `unit_id` 或 `material_id`。镜头跟随当前视频，素材锁定插入时的版本。静图默认 3 秒，可传 `duration`，或用 `set_trim` 从 0 调整出点。视频用 `trim: {source_in, source_out}`。
- `add_audio` 指定 `material_id`、绝对起点 `start`、`role`，可传 `trim`、`volume`、`fade_in`、`fade_out`。配乐 `music` 按响度校准，默认音量 0.25、淡入淡出各 1 秒。音效 `sfx`、环境音 `ambience` 和外部配音 `voiceover` 保持原响度，默认无淡入淡出。可重叠，外部配音不改变剧本、字幕或旁白策略。
- 按 `audio_clips[].id` 用 `update_audio` 修改或 `delete_audio` 移除。素材缺失时用 `rebind_material` 指定 `clip` 和新的 `material_id` 保留原区间。检查 `issues` 后再导出。

## 时间线回滚、改名与删除

- **回滚修订**：先用 `mcp__arcreel__get_timeline`（`view="revisions"`）定位修订，再调 `mcp__arcreel__restore_timeline_revision` 恢复并重读汇报。
- **改名与删除**：改名用 `mcp__arcreel__rename_timeline`；删除用 `mcp__arcreel__delete_timeline`（移入项目回收站，可在 Web「项目设置 → 文件与备份」或经回收站找回；有在途渲染任务时待结束后再删）。

## 出片

- **无视频交付**：未生成视频或仅交付分镜图的项目，不要求配置视频模型，可引导作者直接在 Web 导出**图片包**、**分镜表 PDF** 或**预演 MP4**（按分镜图时长配合旁白与字幕）。
- **成片与剪映草稿**：调用 `mcp__arcreel__export_timeline`，成片传 `format="final_cut"`，剪映草稿传 `format="jianying_draft"`；仅说「出片」时出成片，剪映草稿只在明确要求时导出。
- **出片前核对**：以最近读取或提交的 `issues` 为准。有 blocking 问题先列出并暂停提交（`applies_to == "with_narration"` 仅挡带旁白版）；有 warning 问题告知后照常提交。时间线缺片时先用 `mcp__arcreel__estimate_generation` 核对缺口与估算金额，再经 `mcp__arcreel__submit_generation` 补齐。
- **交付**：外部 MCP 宿主提交后按 `poll_after_seconds` 轮询 `mcp__arcreel__get_generation_status` 至 `done: true`。确认终态成功且产物可用后再交付：成片给出下载链接与验收结果（音视频时长与时间线明显不一致时指出）；剪映草稿告知已生成、请在 Web 端下载并填写本机剪映草稿目录。失败或取消时如实报告状态与恢复方式。
