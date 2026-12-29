# dashscope-kling-v45-video

`kling/kling-v4.5-preview-video-generation` 使用[百炼可灵视频生成 API](https://help.aliyun.com/zh/model-studio/kling-video-generation-api-reference)的常规生成流程。异步提交、外部图片、续跑和计量见[百炼可灵视频](../providers/dashscope.md#百炼可灵视频)。

- 文生视频必须提供 `input.prompt`。图生视频可省略提示词，`input.media` 接受 `first_frame` 或首尾帧组合。传入 `last_frame` 时必须同时提供首帧。
- `parameters.resolution` 默认发送 `1080p`，也可指定 `480p`。不发送 `mode`。有首帧时省略 `aspect_ratio`，画面比例跟随首帧。
- 两档均直接取回当次生成的视频。暂不支持通过 `draft_id` 将样片转为正片，也不支持参考图、参考视频、编辑、延长、`element_list`、`voice_list` 或 `keep_original_sound`。
- 代码入口为 `lib/backends/video_backends/dashscope.py::DashScopeKlingV45VideoBackend`。
