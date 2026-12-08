---
paths:
  - "lib/backends/**"
  - "lib/custom_provider/**"
  - "lib/config/**"
  - "lib/billing/**"
  - "lib/prompts/prompt_builders*.py"
  - "agent_runtime_profile/**"
  - "docs/api-docs/**"
---

# 供应商能力与契约

### 能力单一真相源，计费提交前按生效快照与媒体类型严格校验

- **能力同源**：按 [ADR 0104](../adr/0104-capability-sources-split-by-dimension.md) 划分能力来源（模型事实归目录，协议能力与请求构造同源，渠道限制归供应商覆盖；成片有声与音轨开关独立）。设置页展示（含 `editable`）、规划约束与执行校验共读同一命中桶的生效快照，不在通道、设置页或提示词模板另写能力数值（叙事节奏秒数及 [ADR 0104](../adr/0104-capability-sources-split-by-dimension.md) / [ADR 0105](../adr/0105-model-name-to-entry-matching.md) 约定的端点校正与保底策略除外）。
- **计费前准入与媒体类型限定**：编排层、试生成与调用通道发出计费请求前共用准入校验：参考图超限或不足、产物格式不支持、`ALWAYS_ON` 收到静音请求或固定槽位超量时在提交前返回结构化错误，不截断或忽略参数后计费。按模型标识查询内置或自定义供应商模型时同时限定目标 `media_type`，未命中或类型不符直接拒绝或按缺失处理，不回退空能力或供应商默认模型。

### 媒体提交与取件重试分界，歧义态不提前回收租约

按 [ADR 0123](../adr/0123-provider-submission-and-retrieval-retry-boundaries.md) 守住提交与取件的歧义边界（单层重试与客户端工厂由 `scripts/audit_conventions.py` 守护）：

- 2xx 后响应解析异常、超时或 5xx 导致的跨尝试歧义均属结果不确定态，向全部外部取图租约与 413 降档重提窗口广播并保留歧义态，禁止按「确定未受理」回收租约或重提。
- 2xx 后流式响应体读取置于 `submit_sdk` / `submit_post` 之外；参考图 413 降档重提在进入不可重提窗口后立即关闭且不由产物 GET 失败触发。新增或改动媒体创建入口时，在公开创建入口断言出站 HTTP/SDK 的实际创建请求次数。

### 续跑已提交的任务按提交时冻结的上下文执行

续跑只取回已提交任务的远端结果，与新调用共用装配与请求链。给共用链路新增调用前拦截（如模型下线/停用）或按当前配置改写请求（如路径覆盖）时，由续跑入口显式声明调用性质（参考 `SubmittedVideoLaneRequest` 与 `lib/custom_provider/path_overrides.py`），按提交时冻结的身份与上下文判定，并补一条提交后配置或生命周期变化时的续跑用例。
