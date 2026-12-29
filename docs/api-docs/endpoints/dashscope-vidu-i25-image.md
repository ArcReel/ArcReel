# dashscope-vidu-i25-image

- [Vidu 图像生成 API](https://help.aliyun.com/zh/model-studio/vidu-image-generation-api-reference) 的 I2.5 Fos 和 Solis 支持异步文生图和参考生图。参考图通过外部 HTTP 或 HTTPS URL 传入。请求优先使用业务空间地址 `wan3_base_url`，留空时使用 `base_url`。
- `size` 由项目画幅比例和目标短边确定。自定义宽高只提供短边。与 [Vidu Q3.1 Fast](dashscope-vidu-image.md) 的分辨率档位协议分开。
- 按 [ADR 0016](../../adr/0016-usage-and-api-estimates.md) 记录响应中的 token 用量和图片张数。提交前用量未知，费用估算不影响生成。
- 代码见 `packages/arcreel-market-core/src/arcreel_market_core/dashscope_image_contract.py::VIDU_I25_IMAGE_CONTRACT`、`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-vidu-i25-image"]` 和 `lib/backends/image_backends/dashscope.py::DashScopeViduI25ImageBackend`。
