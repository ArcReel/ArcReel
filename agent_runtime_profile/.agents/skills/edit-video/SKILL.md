---
name: edit-video
description: 在剪辑时间线上剪辑一集、审片挑版本、配 BGM、删除或回滚时间线，并按要求出成片或导出剪映草稿。本集视频已齐要剪一版，或用户要求调整片段、配乐、整理时间线与出片时使用。
---

# 剪辑视频

一集的成片形态只记录在剪辑时间线上：预览、成片与剪映草稿都从时间线生成，剪辑与出片全部经 `mcp__arcreel__*` 工具完成。

## 一轮剪辑

用户每提出一次剪辑要求走一轮，每轮以一次交付结束：

1. **确定剪辑时间线**：调用 `mcp__arcreel__get_timeline({"view": "list", "episode": <集 ID>})` 列出本集时间线（务必传目标集 ID）。
   - 尚无时间线：调用 `mcp__arcreel__create_timeline({"episode": <集 ID>, "name": "完整版"})` 按脚本新建。
   - 用户点名则用对应条；未点名取最近修改时间最新的一条；存在歧义时先向用户确认。

   完成标准：拿到唯一时间线 ID。
2. **读取**：调用 `mcp__arcreel__get_timeline({"view": "detail", "timeline": ...})` 读取片段与 `issues`，将用户要求对应到片段编号（如 `c3`）。仅要求出片时读完直奔「出片」。首轮剪辑（新建时间线或首次剪一版）若 `issues` 含 `narration_missing`，先按 [generate-narration-audio](../generate-narration-audio/SKILL.md) 补齐缺失旁白并重读时间线，再完成「首轮全量审阅」。

   完成标准：每条要求定位到具体片段；首轮剪辑具备全部视频单元审片报告，TTS 项目已补齐旁白或记下缺口。
3. **剪辑决策（L1）**：结合用户要求、片段时长与 `issues` 决策：
   - **结构**：取舍、重排或复用片段。大规模重构前先用 `mcp__arcreel__copy_timeline({"timeline": ..., "revision": <读到的修订号>, "name": ...})` 复制保留原版退路，并告知新时间线名称。
   - **看画面**：首轮以审片报告为准；追问少量片段时直接用 `mcp__arcreel__inspect_video_units` 看联系表判断（`BLACK` / `FREEZE` 为疑似缺陷需看图确认，`CUT` 为镜头切换点）。
   - **节奏**：入出点贴着 `CUT` 切点帧或前一帧定；截去片头/片尾坏段时坏段 `end` 作候选入点、`start` 作候选出点。
   - **衔接与声音**：可按 `segment_break` 设转场；按要求调原声音量；配乐按「配 BGM」执行；旁白越界/相撞按「旁白放不下时」执行。
   - **版本**：同一镜头在所有剪法中都使用当前选中的视频。换版后各片段保留原入出点和占时，新视频过短时标出缺口。本集仅此一条时间线时可用 `mcp__arcreel__restore_resource_version({"resource_type": "video", "resource_id": ..., "version": ...})` 直接切换（不收费）。若 `get_timeline(view="list", episode=...)` 显示本集还存在其他时间线，先核查引用该单元的其他时间线并告知影响，获用户明确同意后再切换。切换后重读受影响的时间线，逐段核对缺口。如果报告 `video_unreadable`，先核对当前版本号与还原条件。经授权后用同一工具选回该版本，补测缺失的时长，再重读。仍无法读取时保留原件，告知用户。
   - **待创作者决定**：不可用素材需重生成或需改写画外音的项，留到第 5 步勾选清单。

   完成标准：本轮每条可执行要求均落到具体操作，不可执行要求记下原因。
4. **提交**：将本轮调整合为一次 `mcp__arcreel__edit_timeline` 提交（`base_revision` 取最近读取值，附面向创作者的一句话摘要）。遇 `revision_conflict` 整批均未写入。用 `get_timeline(view="detail")` 重读最新剪辑，核对节奏和相邻片段后重新规划，禁止只换修订号重放；无可执行调整则直接交付。

   完成标准：调整提交成功或确认无需提交。
5. **交付**：按「一轮结束的交付」一次输出改动总结、「跳到这里看」链接与勾选清单。

## 首轮全量审阅

首轮把时间线用到的每个视频单元（含候选版本）全部审看一遍，细则见[审片细则](references/footage-review.md)。

1. **分组**：从 `get_timeline(view="detail")` 收集去重后的视频单元 ID，按场景或相邻顺序每组 6～10 个；同一单元连同其候选版本归入同一组。
2. **审阅**：内嵌宿主在同一条消息中为每组并行调用 `delegate_task(role="review")` 派发只读审片子会话（附[审片细则](references/footage-review.md)，传剧本路径、本组视频单元 ID 与报告要求，联系表留在子上下文）；外部 MCP 宿主按[审片细则](references/footage-review.md)调用 `mcp__arcreel__inspect_video_units` 完成审阅。报告至少回答：能否使用、可用区间及依据、问题及时间点、版本排序、是否建议重新生成（含提示词修改方向）。
3. **汇总**：按报告挑版本、定截取；建议重生的单元记入待创作者决定。

完成标准：时间线用到的每个视频单元均有审片结论，缺项补审。

## 一轮结束的交付

同一条消息内交付三部分：

1. **改动总结**：按片段编号说明改了什么、为什么改（含所选视频版本），列出剩余 blocking 与 warning 级 `issues` 及未能满足的要求。
2. **「跳到这里看」链接**：每条问题附一条 `/app/` 开头、不带域名的 Markdown 链接（项目名按路径段 URL 编码）：
   - 落在时间线片段上：`/app/projects/{项目名}/episodes/{集 ID}?view=edit&tl={剪辑时间线ID}&t={秒}`（`t = 片段 start + 问题时间点 − 片段入点`）。
   - 落在未进时间线的视频单元上：`/app/projects/{项目名}/episodes/{集 ID}?unit={单元ID}&t={秒}`（`t` 为该视频单元自身时间）。
3. **勾选清单**：存在待决定事项时一次问完（内嵌宿主用 `AskUserQuestion` 多选 `multiSelect: true`，每类一题）：
   - **重新生成**：先用 `mcp__arcreel__preview_video_generation` 预检（`target` 取 `selected` 列出候选单元，`force: true`）。每项写明视频单元、问题与时间点、是否改提示词、预计费用与档位变化，并附「全部重新生成」及合计费用。若其他剪法也引用这些镜头，说明新视频被选中后对各片段的影响，尤其是可能出现的缺口。`blocked` 单元不进选项而在总结中说明缺口。
   - **改写画外音**：每项写明原文 → 改后文字与预计缩短秒数。

   选项过多时按场景合并并标明包含单元与合计费用；无待决定事项时不发清单。

## 执行勾选项

创作者勾选确认的项目直接执行，不重复追问：

- **重新生成**
  1. 记下每个选中单元当前版本号（时间线内取 `video_version`，其余调 `list_resource_versions` / `inspect_video_units`）；需改提示词先调 `mcp__arcreel__patch_episode_script`。
  2. 用一次 `mcp__arcreel__submit_video_generation` 提交全部选中项（`target.scope: "selected"`、`force: true`、原样带预检 `confirmed_request_durations`）。若报价或档位有变则重新告知确认。
  3. 完成后只把 `succeeded` 单元经 `delegate_task(role="review")`（外部宿主按[审片细则](references/footage-review.md)）对比旧版本号验收。
  4. 新版不如旧版时用 `mcp__arcreel__restore_resource_version({"resource_type": "video", ...})` 切回旧版并重读时间线；按报告重设入出点并 `edit_timeline` 后交付。
- **改写画外音**：先 `mcp__arcreel__patch_episode_script` 改写画外音，再调 `mcp__arcreel__generate_narration_audio` 传 `segment_ids` 重合成对应配音。

## 旁白放不下时

`narration_overrun` 与 `narration_source_collision` 均为 warning，不阻断出片，按授权边界分三级处理：

- **仅调时间线（直接做）**：放宽截取、单时间线场景下换视频版本（本集存在其他引用该单元的时间线时须先告知影响并获确认）、插同单元额外片段、尾部定格延长、`place_narration` 改挂旁白、压低原声音量。
- **改写画外音（先确认）**：放入勾选清单按「执行勾选项」执行。
- **重新生成更长视频（先改编排时长再确认）**：说明目标时长与预计费用，获同意后改时长并重生成。

## 改字幕显示文字

字幕只是显示错字、断句或用词要调整时，用 `set_subtitle` 改这条时间线上一句字幕的显示文字，不改台词、不重新配音。台词本身要改时走 `patch_episode_script`，配音随之按需重合成。

1. 用 `mcp__arcreel__get_timeline({"view": "detail", ...})` 读当前修订，在 `clips[]` 里找到要改的片段；它的 `subtitles[]` 只列当前剪法中实际出现的字幕。直接取每句的 `index`（镜头内第几句，从 0 起）、`source`（原句）和 `text`（当前显示文字）。裁切后仍沿用镜头内的序号，例如只剩第三句时也用 `index: 2`。
2. 在 `edit_timeline` 里提交 `{"op": "set_subtitle", "clip": "<片段 ID>", "index": <index>, "source": "<原句>", "text": "<新文字>"}`；`text: null` 恢复原句。只改这一个片段上的这一句：同一镜头里重复的句子、同一镜头在其他片段里的复用都不受影响。
3. 原句在镜头里只出现一次时可省略 `index`；重复时省略会返回 `operation_invalid`（`field: "index"`，`allowed` 列出各句序号），对照当前片段的 `subtitles[]` 补上 `index` 重提。新增或改写时，原句对不上会被拒绝，重读 detail 后再定位。

原句变动或被裁掉时，`subtitle_overrides[].active` 为 false。要撤销这条改字，取该记录的 `clip`、`index` 和 `source`，用 `set_subtitle` 提交 `text: null`。保留的改字会在原句和显示区间恢复后重新生效。

分割用 `{"op": "split", "clip": "c1", "source_at": 2.5}`。`source_at` 从源素材开头计秒，切点两侧各留至少 0.1 秒画面。后半段沿用原片段的改字。单独用 `insert` 复用镜头时，新片段从原句开始。删除片段会一并移除它的改字。

## 配 BGM

BGM 音频文件由创作者在 Web 端剪辑视图上传；摆放操作随本轮 `edit_timeline` 一起提交：

1. 调用 `mcp__arcreel__get_timeline({"view": "bgm"})` 列出项目 BGM；点名用指定首，未点名按情绪挑最贴合的一首并在总结说明；无合适 BGM 时请创作者在 Web 剪辑视图上传。
2. 用 `insert_bgm` 按时间线绝对起点摆放；需拼多段时下一段 `start` 接上一段结束时间（`start + source_out − source_in`）不重叠，拼接处淡出淡入设约 0.5 秒；超出末尾自动截断淡出。

完成标准：覆盖目标区间、彼此不重叠且无 `bgm_missing`。

## 回到旧修订、改名与删除时间线

- **回滚修订**：用 `mcp__arcreel__get_timeline({"view": "revisions", "timeline": ...})` 定位修订，再调 `mcp__arcreel__restore_timeline_revision({"timeline": ..., "base_revision": <读到的 latest_revision>, "revision": <恢复目标>})` 回滚并重读时间线汇报当前状态。
- **改名**：调用 `mcp__arcreel__rename_timeline({"timeline": ..., "name": ...})`（不产生新修订）。
- **删除**：调用 `mcp__arcreel__delete_timeline({"timeline": ...})` 移入项目回收站（若有在途渲染任务返回 `edit_timeline_render_in_progress`，须待渲染结束后再删）。

## 出片

交付物分两种：成片（`mcp__arcreel__render_final_cut`）与剪映草稿（`mcp__arcreel__export_jianying_draft`）；仅说「出片」时出成片，剪映草稿只在明确要求时导出。

1. **核对问题**：以最近读取/提交的 `issues` 为准。有 blocking 问题先列出并暂停提交（`applies_to == "with_narration"` 仅挡带旁白版）；有 warning 问题告知后照常提交（用户要求先修则回到「一轮剪辑」）。
2. **提交**：`narration` 与 `burn_subtitles`（仅成片）按用户要求传参，未提则省略取默认。被拒时按问题码与片段说明改法。
3. **交付**：外部 MCP 宿主提交后须先按 `poll_after_seconds` 轮询 `mcp__arcreel__get_generation_batch` 至 `done: true`（在途任务不得提前交付）。确认终态成功且产物可用后再交付：成片给出下载链接与验收结果（音视频时长与时间线明显不一致时指出）；剪映草稿告知已生成、请在 Web 端下载并填写本机剪映草稿目录。若终态为失败或取消，如实报告状态与可用恢复方式。
