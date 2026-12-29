# dashscope-pixverse-reference-video

- [PixVerse 参考生视频 API](https://help.aliyun.com/zh/model-studio/pixverse-reference-to-video-api-reference) 给出 V7 的素材格式、引用方式、生成参数、异步任务查询与计费时长。ArcReel 通过百炼业务空间域名 `wan3_base_url` 提交任务，留空时使用 `base_url`。续跑使用提交时保存的地址。
- `pixverse/pixverse-v7-r2v` 可传参考图片、参考音频或两者。两类素材都需要公网 HTTP(S) 地址，由对象存储或实例公网回源提供。使用自然语言时可省略素材名。提示词中的 `@图片N` 和 `@音频N` 分别按图片和音频的传入顺序编号，从 1 开始。本端点不接收参考视频。文生和首帧图生使用 [dashscope-pixverse-video](dashscope-pixverse-video.md)。
- [百炼模型价格](https://help.aliyun.com/zh/model-studio/model-pricing) 列出视频生成价格。参考图片和参考音频不另计时长。
- 代码入口为 `lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-pixverse-reference-video"]` 和 `lib/backends/video_backends/dashscope.py::DashScopePixVerseReferenceVideoBackend`。
