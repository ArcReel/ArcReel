# dashscope-pixverse-video

- 协议：[PixVerse 文生视频 API](https://help.aliyun.com/zh/model-studio/pixverse-text-to-video-api-reference)、[PixVerse 图生视频（基于首帧）API](https://help.aliyun.com/zh/model-studio/pixverse-image-to-video-api-reference)；本端点用于通过百炼业务空间域名（内置百炼配置项 `wan3_base_url`，留空回落通用域名）发起异步文生视频与首帧图生视频请求，支持外部 HTTP/HTTPS URL 首帧图、分辨率档位、画幅比例与音轨开关
- 计费：[pixverse-v6-max-t2v 原价](https://help.aliyun.com/zh/model-studio/pixverse-v6-max-t2v)、[pixverse-v6-max-it2v 原价](https://help.aliyun.com/zh/model-studio/pixverse-v6-max-it2v)
- 代码：`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-pixverse-video"]`、`lib/backends/video_backends/dashscope.py::DashScopePixVerseVideoBackend`
