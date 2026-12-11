# dashscope-happywan-video

- 协议：[HappyWan 视频生成 API](https://help.aliyun.com/zh/model-studio/happywan-video-generation-api-reference)（2026-12-10 核对）；本端点通过百炼业务空间 MaaS 域名异步提交与轮询视频生成任务（内置百炼读取 `wan3_base_url`，自定义供应商使用其 `base_url`），支持文生视频、首尾帧图生视频及参考图/参考音频生视频。`happywan` 与 `happywan-prime` 共用本端点，请求形态由端点决定，不按模型名分支。
- 参数与输入：所用主题包括 `input.prompt`、`input.media[]`（`first_frame`、`last_frame`、`reference_image`、`reference_audio`）、`parameters.resolution`、`parameters.duration`、`parameters.ratio`、`parameters.audio`、`parameters.reference_task_type` 与 `parameters.watermark`。首尾帧与参考图/参考音频互斥；有首帧或尾帧时发送 `ratio=adaptive` 与 `reference_task_type=auto`，参考图/音频模式发送 `reference_task_type=reference`；不发送未声明的 `seed` 或智能时长 `-1`。具体字段上限与媒体规格见官方原文及端点实现；音频时长探测不可用或远端图片无法本地读取像素元数据时交由上游校验。
- 结果与计量：无视频输入时按 `usage.output_video_duration` 计输出秒数并保留供应商返回的小数精度，不取包含输入时长的 `usage.duration`；缺失或无效时回落请求时长。兼容整数结果时长仍按 half-up 取整，精确输出秒数经 `VideoGenerationResult.usage_output_seconds` 交给计费链路。
- 计费：[模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)的「HappyWan-视频生成」北京地域章节；按分辨率档位与输出秒数计费，音轨开关不改变单价。模型事实、可选规格与具体单价由模型目录维护（最低应用版本见 `arcreel_catalog_core.endpoints::BUILTIN_ENDPOINTS`）。
- 范围边界：不接受参考视频，不暴露视频编辑、视频延长及对应 `reference_task_type` 请求语义，也不接入输入视频计费。
- 代码：`lib/backends/video_backends/dashscope.py::DashScopeHappyWanVideoBackend`、`lib/backends/dashscope_shared.py::extract_output_video_seconds`、`lib/backends/video_backends/metering.py::video_usage`、`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["dashscope-happywan-video"]`。

目录对接样本见 [`tests/fixtures/provider_contracts/dashscope-happywan.catalog.json`](../../../tests/fixtures/provider_contracts/dashscope-happywan.catalog.json)，包含模型条目、价格与百炼清单挂接，已由 catalog-core 校验。实际模型上架由独立的 `ArcReel/arcreel-catalog` 仓库在应用合入、发版后同步，本仓样本不代表已上架。
