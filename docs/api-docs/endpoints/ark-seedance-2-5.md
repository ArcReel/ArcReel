# ark-seedance-2-5

- 协议：[火山方舟创建视频生成任务](https://www.volcengine.com/docs/82379/1520757?lang=zh)；Seedance 2.5 请求体不包含 `service_tier`，传入首帧时画幅比例仅支持自适应；参考图槽位支持素材引用，详见 [Seedance 人像素材使用指南](https://docs.volcengine.com/docs/ark/seedance-portrait-asset-guide?lang=zh)
- 样片与转正片：通过显式 `draft: true` 触发 480p 样片（与常规 `480p` 直出严格区分），样片引用取任务 `id`（2026-10-28 起有效期 14 天）；转正片向 `/contents/generations/tasks` 提交 `content: [{"type": "draft_task", "draft_task": {"id": ...}}]` 与目标 `resolution`（`1080p`/`4k`），禁止重复传提示词、素材、时长与画幅比例。
- 计费：[火山方舟定价](https://www.volcengine.com/pricing?product=ark_bd&tab=1)；视频 token 按 2.5 版本的输出像素表预估
- 代码：`lib/custom_provider/endpoints.py::ENDPOINT_REGISTRY["ark-seedance-2-5"]`、`lib/backends/video_backends/ark.py::SEEDANCE_2_5`、`lib/backends/video_backends/ark.py::Seedance25VideoBackend`
