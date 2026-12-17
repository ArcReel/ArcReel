# ModelGo

[平台概览](https://modelgo.ai/zh/docs/quickstart/overview)介绍 API Key 和接入方式。模型发现使用 `GET https://api.modelgo.ai/v1/models`。

- [文本协议](https://modelgo.ai/zh/docs/models/text/model-protocol-parameters)支持 Chat Completions、Responses 和 Anthropic Messages。
- [Gemini 图像](https://modelgo.ai/zh/docs/models/images/gemini-image)使用 `/v1beta/models/{model}:generateContent`。[Seedream](https://modelgo.ai/zh/docs/models/images/seedream) 的 4.0 和 5.0 系列共用 `/v1/images/generations`。
- [Seedance](https://modelgo.ai/zh/docs/models/video/ark) 使用方舟 SDK 兼容路径 `/api/v3/contents/generations/tasks`。
- [MiniMax 视频](https://modelgo.ai/zh/docs/models/video/minimax)将任务 ID 直接追加到 `/minimax/v2/video_generation` 查询进度。[MiniMax 语音合成](https://modelgo.ai/zh/docs/models/audio/minimax)使用 `/v1/t2a_v2`。
