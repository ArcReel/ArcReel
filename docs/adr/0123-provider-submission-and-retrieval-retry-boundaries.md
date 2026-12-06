---
status: accepted
---

# 媒体生成按提交与取件分别重试

媒体生成（图像、音频、视频及声明式端点）按「单层共享提交重试 + 独立的取件重试」划分边界。提交阶段与轮询、二次取件、产物下载严格分离：生成成功后的取件故障只在取件预算内重试，绝不重新发起提交；提交阶段只保留共享层唯一一层重试，避免第三方 SDK 内建重试与业务重试嵌套放大。

## 提交

所有直连 HTTP 与第三方 SDK 媒体入口统一经共享提交执行器（`submit_post`、`submit_sdk`）发起提交，执行唯一一层重试（`should_retry_submit`，默认最多 3 次，指数退避加抖动，响应头带有效 `Retry-After` 时优先遵守）：

- **重试策略**：参照主流 SDK 惯例，对建连/传输错误、超时、HTTP `408` / `409` / `429` / `5xx` 以及等价的 gRPC 瞬态状态码（`UNAVAILABLE`、`DEADLINE_EXCEEDED`、`RESOURCE_EXHAUSTED`、`ABORTED`、`INTERNAL`）重试；对其余 `4xx`、本地协议或请求构造错误、确定性业务拒因与 `NonRetryableError` 立即失败。判定只看结构化异常类型与状态码，不做异常消息字符串子串匹配。
- **关闭 SDK 内建重试**：所有第三方 SDK 客户端统一经各自共享工厂（`openai_shared`、`ark_shared`、`grok_shared`、`gemini_shared`）创建，并在工厂内强制关闭 SDK 内建及隐式传输重试，避免 `SDK × 业务层` 的嵌套放大；各锁版本 SDK 关闭重试的具体实现细节随工厂代码注释维护。
- **同步生成超时**：同步返回结果的图像与音频 HTTP 提交入口默认采用 300 秒单次超时（长耗时端点如 MiniMax H3 图像 600 秒、Grok 音频 900 秒按端点放宽），避免因客户端过早超时引发不必要的重试。
- **参考图降档重提边界**：只有确定尚未受理的提交遇到请求体超限时，才按 [ADR 0012](0012-reference-compression-conservative-ceiling.md) 降低参考图上传档位；GET 或 HEAD 取件失败不触发降档。后端通过单向回调 `on_provider_resubmit_unsafe` 关闭降档重提窗口——异步视频后端在任务创建后（可接续通道在供应商任务号持久化后）触发，不透明的同步调用在进入调用前关闭。任务号持久化与重启恢复见 [ADR 0007](0007-orphan-tasks-not-requeued-on-restart.md)。

## 取件

轮询、二次取件和产物下载都在提交返回之后执行，各自使用独立的有限重试预算（`poll_with_retry`、`with_artifact_retry`）处理网络错误、429 与 5xx，失败绝不回退重提生成。轮询和异步结果 CDN 下载可将 404 视为资源尚未就绪，视频下载也可重试任务进入终态后短暂返回的 403；对签发时即可取回的预签名对象地址，403 与 404 立即失败。声明式端点在二次取件和产物下载阶段复用同一套预算规则。

若供应商任务已成功但取件耗尽预算，支持接续的通道记录 `artifact_download_failed`，用户可通过「重试下载」重查原任务并重新取件。「重试下载」按 `api_calls.task_id` 定位原调用：首次取件耗尽预算后该调用可能已结算为 `failed`，接续取件再次耗尽时可能仍为 `pending`，两种情况下都会将该调用重新置为 `pending` 并清除旧的失败原文与结构化错误，确保后续重新结算成功时正确呈现结果。调用与任务的关联及用量投影见 [ADR 0076](0076-usage-record-is-projection-of-provider-calls.md)。

## 否决的替代方案

**提交结果不明时不自动重试（#687、#4223）**：此前尝试将读超时、读写断连与网关 `502` / `504` 归为 `AmbiguousSubmitError` / `AmbiguousGatewaySubmitError` 并立即终态失败，以最大限度回避非幂等提交重复计费。该方案最终放弃：实际使用中跨境网络、代理缓冲与上游瞬时故障在提交阶段并不罕见，遇错即停后用户仍普遍手动重试，收益有限，反而迫使各后端维护歧义异常映射、网关状态码特例与业务码白名单改判，且掩盖了真正导致重复提交的结构性缺陷（取件失败触发整段重提、SDK 内建重试与业务重试叠乘）。收口这两类结构性问题后，提交层收敛为单层、最多 3 次的主流 SDK 惯例可同时保证成功率与低维护成本。历史库中已落盘的 `submit_ambiguous` / `submit_gateway_ambiguous` 失败码保留只读解析与展示兼容。

实现入口见[媒体后端运行时](../../lib/backends/backend_runtime.py)与[声明式端点后端](../../lib/custom_provider/declarative_backend.py)；仓库级静态检查见[约定审计脚本](../../scripts/audit_conventions.py)（禁止媒体后端挂重试装饰器或绕过共享工厂直建 SDK 客户端）。文本生成的重试边界见 [ADR 0047](0047-text-backend-retry-wraps-single-call-only.md)。
