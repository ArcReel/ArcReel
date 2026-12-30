# dashscope-kling-v45-video

`kling/kling-v4.5-preview-video-generation` 使用[百炼可灵视频生成 API](https://help.aliyun.com/zh/model-studio/kling-video-generation-api-reference)的常规生成流程。异步提交、外部图片、续跑和计量见[百炼可灵视频](../providers/dashscope.md#百炼可灵视频)。

- 文生视频必须提供 `input.prompt`。图生视频可省略提示词，`input.media` 接受 `first_frame` 或首尾帧组合。传入 `last_frame` 时必须同时提供首帧。
- `parameters.resolution` 默认发送 `1080p`，也可指定 `480p`。不发送 `mode`。有首帧时省略 `aspect_ratio`，画面比例跟随首帧。
- 480p 样片完成后从轮询结果 `output.id`（非 `output.task_id`）采集样片引用 ID（契约有效窗口 14 天）；转 1080p 正片调用同一 `video-synthesis` 端点，请求体仅传 `model` 与 `input.draft_id`（省略提示词、素材与冲突参数）。暂不支持参考图、参考视频、编辑、延长、`element_list`、`voice_list` 或 `keep_original_sound`。
- 代码入口为 `lib/backends/video_backends/dashscope.py::DashScopeKlingV45VideoBackend`。
