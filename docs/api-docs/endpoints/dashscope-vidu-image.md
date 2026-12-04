# dashscope-vidu-image

- 协议：[Vidu 图像生成 API](https://help.aliyun.com/zh/model-studio/vidu-image-generation-api-reference)；本端点：北京地域业务空间域名（内置百炼在高级配置「业务空间接口地址（Wan 3.0 / PixVerse / Vidu）」即 `wan3_base_url` 中填写，留空回落通用域名），异步 `POST /api/v1/services/aigc/image-generation/generation`（须带 `X-DashScope-Async: enable`）+ `GET /api/v1/tasks/{task_id}`，支持文生图、参考生图与图片编辑（最多 14 张外部 HTTP/HTTPS URL 参考图，支持 JPG/PNG/WEBP、单图宽高比 1:4～4:1、总大小不超过 50 MB）、`parameters.resolution`（档位由目录条目持有，默认 1K）与 `parameters.aspect_ratio`；`viduq3.1-fast_reference2image` 的 `seed` 不生效，产物元数据不回写请求 `seed`
- 计费：[viduq3.1-fast_reference2image 原价](https://help.aliyun.com/zh/model-studio/viduq3-1-fast-reference2image)
- 代码：`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-vidu-image"]`、`lib/backends/image_backends/dashscope.py::DashScopeViduImageBackend`
