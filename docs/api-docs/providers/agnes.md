# agnes

Agnes OpenAI-compatible 文本、图片与视频媒体 provider。

- 总入口：[Agnes AI official model catalog](https://github.com/AgnesAI-Labs/AgnesAI-Models)
- 接口与能力：[Model catalog](https://github.com/AgnesAI-Labs/AgnesAI-Models/blob/main/MODEL_CATALOG.md) 及其中的官方模型文档链接
- 计费：[Pricing](https://wiki.agnes-ai.com/en/docs/pricing.md)（官方定价页；促销价格以平台公告和账户账单为准）
- 限流与配额：[Current rate limits](https://github.com/AgnesAI-Labs/AgnesAI-Models/blob/main/MODEL_CATALOG.md#current-rate-limits)、[Current subscription quotas](https://github.com/AgnesAI-Labs/AgnesAI-Models/blob/main/MODEL_CATALOG.md#current-subscription-quotas)
- 简介来源（`lib/i18n/<locale>/providers.py` 的 `provider_desc_agnes`，只写平台是什么，不列模型与能力）：[Agnes AI](https://agnes-ai.com)、[Agnes AI API overview](https://agnes-ai.com/en/docs/overview)
- 代码：`lib/config/registry.py::PROVIDER_REGISTRY["agnes"]`、`lib/backends/text_backends/openai.py::OpenAITextBackend`、`lib/backends/image_backends/agnes.py::AgnesImageBackend`、`lib/backends/video_backends/agnes.py::AgnesVideoBackend`、`lib/backends/agnes_shared.py::agnes_base_url`

视频调用端点分为 `agnes-video-2`（`AgnesVideoBackend`）与 `agnes-video-2-5`（`Agnes25VideoBackend`）。请求体结构、轮询方式、音轨与参考图槽位均由端点决定；2.5 版本的分辨率限制读取自模型条目的 `resolutions`，缺失时仅受端点支持的档位约束。

在 2.5 端点上，首帧和首尾帧请求（`keyframe`）省略 `aspect_ratio`，输出宽高比跟随输入图片。文生视频（`text`）和参考生视频（`reference`）会校验并发送项目指定的宽高比。支持的比例见 [Agnes Video 2.5](https://wiki.agnes-ai.com/en/docs/agnes-video-25.md) 和 [Agnes Video 2.5 Flash](https://wiki.agnes-ai.com/en/docs/agnes-video-25-flash.md)。
