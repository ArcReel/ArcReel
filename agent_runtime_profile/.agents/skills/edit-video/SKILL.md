---
name: edit-video
icon: scissors
description: 审看素材、挑选版本、剪辑时间线，调整配音、配乐与字幕，补片或导出成片和剪映草稿。
---

# 剪辑与交付

用 `mcp__arcreel__get_timeline` 找到目标剪辑时间线，读取详情、修订号和 `issues`。首次装配用 `mcp__arcreel__create_timeline` 按脚本建立，另剪一版时复制已有时间线；重命名或删除时间线用 `mcp__arcreel__rename_timeline` / `mcp__arcreel__delete_timeline`（删除进入回收站，可用 `mcp__arcreel__restore_trash_record` 恢复）。只改字幕、音量或导出就限定在该任务内。整集首剪先看素材，再定切点。

## 审片与选版

- 逐段查看唤醒摘要中的 `evaluation`，按剧本筛查动作完整性，用 `mcp__arcreel__inspect_media` 复查存疑片段。若某段关键视频缺少评估记录，或 `mcp__arcreel__evaluate_media` 不可用，先用联系表和 `detect_signals` 初筛，再用 `mcp__arcreel__inspect_media` 检查该片段。仅凭联系表图像无法判断台词是否说完。需要核实台词完整性时，若未评估音频或无法确认评估包含音频，用 `mcp__arcreel__inspect_media` 定位片段，再播放原声，逐句对照剧本核听。无法核听时标明「音频未核实」。若有未被创作者忽略的 `recommended_out_sec`，优先试收紧片段出点并核对尾音。在 `timestamps_seconds` 指定源视频时间复查前后帧。本地会话模型支持时直接看、听真实文件。联系表无法证明台词清晰或口型同步。
- `BLACK` 可能是转场，`FREEZE` 可能是刻意定格，`CUT` 可能是镜内切换。对照脚本和相邻帧判断。`signal_warning` 表示信号检测不可用，仍可审看联系表，不得据此宣称没有异常。记录镜号、版本、时间点和可用区间。读不到的片段注明未核验。
- 坏段在片头就从其结束处试切，在片尾就截到其开始处。切在动作或反应上，保留对白间的呼吸和接话，检查动作方向、视线与声场衔接。先试截取或换已有版本，避免为可剪掉的问题重生成。
- 用 `mcp__arcreel__list_resource_versions` 比较版本。`mcp__arcreel__restore_resource_version` 换视频会影响同集所有引用该镜头的剪法，原入出点与占时保留。先核对影响，换后重读检查缺口。`video_unreadable` 时保留原件，检查可读版本。

## 编辑与声音

把同轮改动用 `mcp__arcreel__edit_timeline` 一次提交，`base_revision` 取自刚读的详情。遇 `revision_conflict` 整批未写入，重读后重算切点与操作。需要回退剪法时查修订历史，用 `mcp__arcreel__restore_timeline_revision` 恢复。

- 仅改显示文字用 `set_subtitle`，按片段可见字幕的原索引定位。`split` 按源素材时间切分，后半段保留改字。`insert` 复用同镜头时从原句开始。真要改台词才改脚本。
- 从素材视图挑选配乐、音效与外部配音，按对白压低配乐和原声，试听转场处的音量。后期配音不强制补 TTS。应用内配音用 `mcp__arcreel__submit_generation` 提交 `narration_audio`，改稿或换音色后只重合成受影响的镜头。
- `narration_overrun` 或 `narration_source_collision` 是警告。先试放宽截取、调整旁白挂点、尾部定格或压低原声。改旁白和付费补长镜头要符合委托与生效权限。缺片先用 `mcp__arcreel__estimate_generation` 预检 `timeline_missing_videos`，提交时带回时间线修订号与选定镜头。跳过的 `no_longer_missing` 不重试。

## 交付

以最新 `issues` 核对导出范围。先处理适用的 `blocking`，`with_narration` 只挡带旁白版。说明剩余 `warning` 后按委托用 `mcp__arcreel__export_timeline` 导出成片（`final_cut`）或剪映草稿（`jianying_draft`）。仅有分镜图时，可在工作台交付图片包、分镜表 PDF 或预演 MP4。

提交回执不代表完成。内嵌会话等待唤醒，外部宿主按 `poll_after_seconds` 查 `mcp__arcreel__get_generation_status` 至终态。中断按 [生成回执](../generate-storyboard/SKILL.md#按回执恢复) 处理。成功后核对产物与时间线时长，抽检片头、关键切点、声画和片尾。给出成片下载链接，或说明如何在工作台下载草稿。报告改动、未核验项和剩余问题，注明镜号、时间线与时间点。
