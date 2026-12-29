# dashscope-kling-omni-video

`kling/kling-v4-flash-omni-reference-video-generation` 使用[百炼可灵视频生成 API](https://help.aliyun.com/zh/model-studio/kling-video-generation-api-reference)的常规生成流程。异步提交、外部图片、续跑和计量见[百炼可灵视频](../providers/dashscope.md#百炼可灵视频)。

- 所有请求都必须提供 `input.prompt`。文生视频省略 `input.media`。图生视频可单独传入 `first_frame` 或 `last_frame`，也可同时传入首尾帧。
- ArcReel 的参考生视频路径按输入顺序发送最多 10 张 `refer` 图片，不能与首帧或尾帧混用。参考图张数单独计量。
- `parameters.mode` 固定为 `std`，按 720P 计量。请求省略 `resolution`。三种生成方式均可指定 `aspect_ratio`。
- 不接入样片转正片（`draft_id`）、参考视频（`feature`）、视频编辑（`base`）、延长、`element_list`、`voice_list` 或 `keep_original_sound`。
- 代码入口为 `lib/backends/video_backends/dashscope.py::DashScopeKlingOmniVideoBackend`。
