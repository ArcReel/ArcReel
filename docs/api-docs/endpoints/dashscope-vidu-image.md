# dashscope-vidu-image

- 协议：[Vidu 图像生成 API](https://help.aliyun.com/zh/model-studio/vidu-image-generation-api-reference)；本端点用于通过百炼业务空间域名（内置百炼配置项 `wan3_base_url`，留空回落通用域名）发起异步文生图、参考生图与图片编辑请求，支持外部 HTTP/HTTPS URL 参考图、分辨率档位与画幅比例；产物元数据不回写无效 `seed`
- 计费：[viduq3.1-fast_reference2image 原价](https://help.aliyun.com/zh/model-studio/viduq3-1-fast-reference2image)
- 代码：`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-vidu-image"]`、`lib/backends/image_backends/dashscope.py::DashScopeViduImageBackend`
