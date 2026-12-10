# dashscope-kling-image

- 协议：[可灵图像生成 API](https://help.aliyun.com/zh/model-studio/kling-image-generation-api-reference)（2026-12-10 核对）；本端点接入 V4 普通单图的文生图、参考图生图、业务空间异步提交与任务查询。内置百炼读取 `wan3_base_url`，自定义供应商使用其 `base_url`。
- 参数与输入：端点契约负责分辨率小写映射、缺省值、参考图数量、格式、体积及尺寸约束；不发送官方未声明的 `seed` 或 `image_type`。参考图按输入顺序提供 HTTP/HTTPS URL。远端素材只有冻结的格式与体积元数据时，像素尺寸由上游校验。
- 结果与计量：普通图像取 `image`，不取 `watermark_image`；按成功响应的输出张数、输入张数及分辨率计量，缺失时按请求回落。价格维度使用目录侧大写分辨率档位。
- 计费：[模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)的「可灵-图像生成」章节；参考图和输出图像均计费，使用 `input_images` 与按分辨率分档的 `output_images`。`credits_consumed` 不作为另一笔费用叠加。
- 输出边界：公共图片接口返回一个产物，无法表达关联组图及可变张数，因此不接入 `result_type=series`、`series_amount`、主体库或 `kling/kling-v4-long-image-generation`。
- 代码：`arcreel_market_core.dashscope_image_contract::KLING_IMAGE_CONTRACT`、`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-kling-image"]`、`lib/backends/image_backends/dashscope.py::DashScopeKlingImageBackend`。Vidu 端点继续使用自己的大写分辨率、seed 与输入约束。

目录对接样本见 [`tests/fixtures/provider_contracts/dashscope-kling.catalog.json`](../../../tests/fixtures/provider_contracts/dashscope-kling.catalog.json)，包含模型条目、价格和百炼清单挂接，已由 catalog-core 校验。官方清单由 `ArcReel/arcreel-catalog` 发布，本仓样本不代表已上架；发布源同步后由正常发版流程刷新出厂快照。
