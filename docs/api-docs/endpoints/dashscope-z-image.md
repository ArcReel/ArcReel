# dashscope-z-image

- 协议见百炼 [Z-Image API](https://help.aliyun.com/zh/model-studio/z-image-api-reference)。`z-image-turbo` 通过 `base_url` 同步调用 `/api/v1/services/aigc/multimodal-generation/generation`，只接受一条文本提示词。带参考图的请求在提交前被拒绝。
- ArcReel 按画幅比例和分辨率计算 `size`，固定发送 `prompt_extend=false`，仅在指定时发送 `seed`。请求省略官方参数表未列出的 `n` 和 `watermark`。
- 从 `output.choices[0].message.content` 读取 `image` 地址并下载一张 PNG。按一张输出图、零张输入图计量，分辨率取实际发送的 `size`。计费见[模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)中的 Z-Image。
- 代码入口为 `lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-z-image"]` 和 `lib/backends/image_backends/dashscope.py::DashScopeZImageBackend`。
