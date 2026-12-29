# dashscope-kling-flash-video

`kling/kling-v4-flash-video-generation` 使用[百炼可灵视频生成 API](https://help.aliyun.com/zh/model-studio/kling-video-generation-api-reference)的常规生成流程。异步提交、外部图片、续跑和计量见[百炼可灵视频](../providers/dashscope.md#百炼可灵视频)。

- 文生视频必须提供 `input.prompt`。图生视频只接受一张 `first_frame`，可省略提示词。端点拒绝尾帧和参考图。
- `parameters.mode` 固定为 `std`，按 720P 计量。请求省略 `resolution`。有首帧时省略 `aspect_ratio`，画面比例跟随首帧。
- 不支持样片转正片（`draft_id`）、参考视频、编辑、延长、`element_list`、`voice_list` 或 `keep_original_sound`。
- 代码入口为 `lib/backends/video_backends/dashscope.py::DashScopeKlingFlashVideoBackend`。
