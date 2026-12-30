# kling-video-model-path

适用于可灵新版 API（路径中包含模型名，仅支持 API Key 鉴权）的文生视频与图生视频。

- 协议：[API 更新公告](https://klingai.com/document-api/updates/api)中的 2026.06.17、2026.07.15、2026.10.28、2026.11.04 更新条目；[Kling 4.0 文生视频](https://klingai.com/document-api/api/video/4-0/text-to-video)与[图生视频](https://klingai.com/document-api/api/video/4-0/image-to-video)、[Kling 4.0 Flash 文生视频](https://klingai.com/document-api/api/video/4-0-flash/text-to-video)与[图生视频](https://klingai.com/document-api/api/video/4-0-flash/image-to-video)、[Kling 3.0 Turbo 文生视频](https://klingai.com/document-api/api/video/3-0-turbo/text-to-video)与[图生视频](https://klingai.com/document-api/api/video/3-0-turbo/image-to-video)中的创建任务与按任务 ID 查询任务
- Kling 4.5 Preview（`kling-4.5-preview`）的[文生视频](https://klingai.com/document-api/api/video/4-5-preview/text-to-video/create-text-to-video.md)与[图生视频](https://klingai.com/document-api/api/video/4-5-preview/image-to-video/create-image-to-video.md)均支持 `480p` 和 `1080p`，默认 `1080p`。首帧可搭配尾帧，画面比例跟随首帧。
- Kling 4.5 Preview 样片与转正片：480p 生成完成后从轮询结果 `data[0].outputs[type=video].id` 采集样片引用 ID（及可选 `outputs[].expires_at`，有效窗口 14 天）；转高清正片提交 `POST /draft-to-video/kling-4.5-preview`（仅传 `draft_id` 与 `settings.resolution="1080p"`，不重复传提示词、素材与时长），轮询与续跑复用 `GET /tasks?task_ids=`。
- [2026.12.25 更新公告](https://klingai.com/document-api/updates/api.md)为 Kling 4.5 Preview 图生视频新增多图参考。向 `POST /image-to-video/kling-4.5-preview` 的 `contents` 数组按顺序传入 1～9 个 `refer_image`，每项的 `url` 可填图片 URL 或 Base64。可用 `settings.aspect_ratio` 指定画面比例，不能同时传入首帧或尾帧。
- 鉴权与域名：[接口鉴权](https://klingai.com/document-api/api/get-started/authentication)中的调用域名与 API Key 鉴权方式；Access Key / Secret Key 仅适用于旧版 API
- 能力：[视频能力地图](https://klingai.com/document-api/guides/capability-map/video)中的首尾帧与音画同出说明；[Kling 4.0 视频使用手册](https://klingai.com/document-api/api/usage-guide/kling-4-0)中关于音画同步默认开启且无开关的说明
- 错误码：[错误码](https://klingai.com/document-api/api/get-started/error-codes)
- 计费：[视频计费（国内站）](https://klingai.com/document-api/pricing/base/video)中的 Kling 4.0、Kling 4.0 Flash、Kling 3.0 Turbo 计费条目；任务查询响应中的 `usage.output_duration`
- 代码：`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["kling-video-model-path"]`、`lib/backends/video_backends/kling_model_path.py::KlingModelPathVideoBackend`、`lib/backends/kling_shared.py::kling_model_path_task`
