---
status: accepted
---

# 视觉提示词只保留纯文本

作者可以整体改写图片和视频提示词。把自然语言反推成固定字段再渲染会丢失内容和语序，保留两种可编辑形态还会让它们相互覆盖。因此只保存一份可直接编辑的提示词。

## Consequences

产品需要独立使用的台词、出场引用和时长仍有结构。参考生视频允许在文稿中用 @ 引用资产，但不能让引用或同一句台词有两份可独立修改的来源。字幕和配音的依据见 [ADR 0089](0089-single-speech-owner-per-video-unit-narration-delivery-per-project.md)。
