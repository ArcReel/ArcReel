# kling

可灵 Kling 图片与视频媒体 provider。

- 总入口：[Kling AI developer documentation](https://app.klingai.com/global/dev/document-api)
- 接口与能力：总入口中的 Image Generation、Text to Video、Image to Video 与 Multi-image to Video API；新版 API（路径中包含模型名）见 [API 更新公告](https://klingai.com/document-api/updates/api)、[图片能力地图](https://klingai.com/document-api/guides/capability-map/image)与[视频能力地图](https://klingai.com/document-api/guides/capability-map/video)
- 新版视频 API 的 `kling-4.5-preview` 支持文生视频、首尾帧和多图参考，见 [kling-video-model-path](../endpoints/kling-video-model-path.md)。
- 模型说明：[Kling Video 3 model guide](https://app.klingai.com/cn/quickstart/klingai-video-3-model-user-guide)、[Kling Image 4.0 使用手册](https://klingai.com/document-api/api/usage-guide/kling-image-4-0)
- 错误码：[Kling AI Error Codes](https://kling.ai/document-api/api/get-started/error-codes)
- 计费：[视频计费（国内站）](https://klingai.com/document-api/pricing/base/video)、[图像计费（国内站）](https://klingai.com/document-api/pricing/base/image)、[图像计费（国际站）](https://kling.ai/document-api/pricing/base/image)、[资源包](https://app.klingai.com/global/dev/document-api/productBilling/prePaidResourcePackage)；出厂快照价目表见 `uv.lock` 锁定的 `arcreel-catalog-data` 包中的 `catalog.json`
- 简介来源（`lib/i18n/<locale>/providers.py` 的 `provider_desc_kling`，只写平台是什么，不列模型与能力）：[Wikipedia: Kling AI](https://en.wikipedia.org/wiki/Kling_AI)、[可灵 AI API 文档](https://klingai.com/document-api)
- 代码：`lib/config/registry.py::PROVIDER_REGISTRY["kling"]`、`lib/backends/image_backends/kling.py::KlingImageBackend`、`lib/backends/image_backends/kling_model_path.py::KlingModelPathImageBackend`、`lib/backends/video_backends/kling.py::KlingVideoBackend`、`lib/backends/video_backends/kling_model_path.py::KlingModelPathVideoBackend`
