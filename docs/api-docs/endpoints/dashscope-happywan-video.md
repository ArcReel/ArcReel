# dashscope-happywan-video

- 协议：[HappyWan 视频生成 API](https://help.aliyun.com/zh/model-studio/happywan-video-generation-api-reference)；核对日期：2026-12-10。
- 计费：[模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)的「HappyWan-视频生成」北京地域价格。
- 代码：`lib/backends/video_backends/dashscope.py::DashScopeHappyWanVideoBackend`。

通过百炼业务空间 MaaS 域名提交 `POST /api/v1/services/aigc/video-generation/video-synthesis`，携带 Bearer 鉴权和 `X-DashScope-Async: enable`。内置百炼复用 `wan3_base_url` 配置；自定义供应商将业务空间域名填入 `base_url`。异步提交取得 `output.task_id`，在同一域名轮询 `GET /api/v1/tasks/{task_id}`，成功后下载 `output.video_url`。任务与下载地址有效期均为 24 小时；续跑仅查询和下载，`UNKNOWN` 按过期处理。

## 支持的请求

`happywan` 与 `happywan-prime` 共用本端点，实际请求形态由端点决定，不按模型名分支。模型事实、可选分辨率、可选时长与价格由模型目录维护，目录发布要求应用版本至少为 `0.40.1`。本仓的 [目录契约 fixture](../../../tests/fixtures/provider_contracts/dashscope-happywan.catalog.json) 供校验结构与计价；实际模型上架由独立的 `ArcReel/arcreel-catalog` 仓库在应用合入、发版后同步。

| 通用输入 | 官方字段 |
| --- | --- |
| 提示词 | `input.prompt`，最多 25000 字符 |
| 首帧、尾帧 | `input.media[]` 的 `first_frame`、`last_frame`，各最多 1 张 |
| 参考图 | `input.media[]` 的 `reference_image`，最多 50 张，保持顺序 |
| 参考音频 | `input.media[]` 的 `reference_audio`，最多 10 段，总时长最多 45 秒，保持顺序 |
| 分辨率 | `parameters.resolution`：`480P`、`720P`、`1080P`；ArcReel 未指定时发送 `720P` |
| 时长 | `parameters.duration`：2–45 的整数秒；本端点不暴露智能时长 `-1` |
| 比例 | `parameters.ratio`：`adaptive`、`21:9`、`16:9`、`4:3`、`1:1`、`3:4`、`9:16`；首帧或尾帧在场时发送 `adaptive` |
| 音轨开关 | `parameters.audio` |

首尾帧与参考图、参考音频互斥；参考图与参考音频可以组合，也可以只传音频。文生与首尾帧模式发送 `reference_task_type=auto`，参考图/音频模式发送 `reference_task_type=reference`；不发送未声明的 `seed`。发送 `watermark=false`。图片通过现有图片输入链路处理，可用内联数据或外部 URL；本地图片校验单边 240–8000 像素、长宽比不超过 8:1、单文件不超过 30 MB。官方接受 JPEG/JPG、PNG、BMP、WEBP、HEIC/HEIF、TIFF、GIF；ArcReel 继续通过现有图片格式转换链路提供图片。音频为 WAV/MP3，每段 2–45 秒、最多 15 MB；上传入口仍沿用产品现有的参考音频长度限制。音频时长探测不可用时沿用现有策略，交由供应商校验；远端图片无法本地读取元数据时也由供应商校验像素限制。

## 输出计量与价格

无视频输入时只计输出秒数，取 `usage.output_video_duration`，保留供应商返回的小数精度，不取包含输入时长的 `usage.duration`。供应商未回报有效输出秒数时回落请求时长。结果中的兼容整数时长仍按 half-up 取整，精确秒数通过 `VideoGenerationResult.usage_output_seconds` 交给计费链路。分辨率取实际发送的档位，音轨开关不改变以下单价。

| 型号 | 480P 输出（元/秒） | 720P 输出（元/秒） | 1080P 输出（元/秒） |
| --- | --- | --- | --- |
| HappyWan | 0.30 | 0.60 | 1.20 |
| HappyWan Prime | 0.45 | 0.90 | 1.80 |

## Out of scope

不接受参考视频，不暴露视频编辑、视频延长及其 `reference_task_type` 请求语义。官方对输入视频另行计费：HappyWan 各档输入单价与输出相同，Prime 输入为 0.27/0.54/1.08 元/秒；当前不登记为可用输入能力，也不接入相应输入计量。待统一能力与输入/输出分开计量机制成熟后再评估。
