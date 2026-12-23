# ModelGo

ModelGo 是赞助商，不在 `PROVIDER_REGISTRY` 里。[`lib/config/sponsors.py`](../../../lib/config/sponsors.py) 的赞助商预设预填一个普通自定义供应商：接口地址 `https://api.modelgo.ai`，OpenAI 兼容模型发现 `GET /v1/models`。赞助结束时删除预设条目即可，已保存的供应商和模型不受影响。

[平台概览](https://modelgo.ai/zh/docs/quickstart/overview)介绍 API Key 和接入方式。接口地址的主机名为 `api.modelgo.ai` 时，模型发现和「按模型 ID 添加」先按模型名推断调用端点，再按预设改写端点，并把请求地址覆盖随模型一起保存：

- [文本协议](https://modelgo.ai/zh/docs/models/text/model-protocol-parameters)支持 Chat Completions、Responses 和 Anthropic Messages。`claude-*` 改用 `anthropic-messages`；`gpt-*` 改用 `openai-responses`，音频、实时、转写和搜索变体仍用 Chat Completions；Gemini 文本改用 `openai-chat`。
- [Gemini 图像](https://modelgo.ai/zh/docs/models/images/gemini-image)使用 `/v1beta/models/{model}:generateContent`，沿用推断端点。[Seedream](https://modelgo.ai/zh/docs/models/images/seedream) 的 4.0 和 5.0 系列共用 `/v1/images/generations`，预设把 Seedream 端点的 `generate` 覆盖为这个路径。
- [Seedance](https://modelgo.ai/zh/docs/models/video/ark) 使用方舟 SDK 兼容路径 `/api/v3/contents/generations/tasks`，无需覆盖。
- [MiniMax 视频](https://modelgo.ai/zh/docs/models/video/minimax)将任务 ID 直接追加到 `/minimax/v2/video_generation` 查询进度，预设覆盖 `minimax-h3` 的 `submit` 与 `poll`。[MiniMax 语音合成](https://modelgo.ai/zh/docs/models/audio/minimax)使用 `/v1/t2a_v2`，无需覆盖。
