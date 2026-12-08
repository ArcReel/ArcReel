---
paths:
  - "lib/backends/**"
  - "lib/custom_provider/**"
  - "lib/config/**"
  - "lib/billing/**"
  - "lib/agent/agent_provider_catalog.py"
  - "lib/prompts/prompt_builders*.py"
  - "agent_runtime_profile/**"
  - "docs/api-docs/**"
---

# 供应商能力与契约

### 能力维度单一真相源，展示、规划与执行共读同一求值快照

按 [ADR 0104](../adr/0104-capability-sources-split-by-dimension.md) 划分能力来源：模型事实归目录条目，协议能力与请求构造同源，渠道限制归供应商模型覆盖；成片是否有声与能否下发音轨开关为独立维度。设置页能力展示与可编辑字段（`editable`）、规划期输入约束、任务候选与执行校验均直接消费同一份按实际命中桶求值的生效快照，不在通道、配置界面或提示词模板里另写能力数值（叙事节奏经验秒数与 [ADR 0104](../adr/0104-capability-sources-split-by-dimension.md) / [ADR 0105](../adr/0105-model-name-to-entry-matching.md) 约定的端点校正或保底策略除外）。

### 计费提交前按生效能力与目标媒体类型严格校验，未命中不回退

编排层、试生成与各调用通道在发出计费请求前共用同一准入校验：参考图超限或不足、产物格式不支持、恒有声（`ALWAYS_ON`）通道收到静音请求或固定槽位超量时，直接在提交前返回结构化错误，不静默截断或忽略参数后照常计费。

按模型标识查询内置或自定义供应商模型时必须同时限定目标 `media_type`；查无匹配或媒体类型不符时直接拒绝或按缺失处理，不回退为空能力或静默落回供应商默认模型。

### 媒体提交只走单层共享策略并与取件重试分界，歧义态不提前回收租约

提交重试（`submit_post` / `submit_sdk`）与取件重试（`poll_with_retry` / `with_artifact_retry`）的机械约束由 `scripts/audit_conventions.py` 检查；审查重点核对 [ADR 0123](../adr/0123-provider-submission-and-retrieval-retry-boundaries.md) 的歧义边界：

- 2xx 后的响应解析异常、超时或 5xx 引发的跨尝试歧义均属于结果不确定态，须向全部外部取图租约与 413 降档重提窗口广播并保留歧义态，禁止按「确定未受理」提前回收租约或触发重新提交。
- 2xx 后的流式响应体读取置于 `submit_sdk` / `submit_post` 之外，参考图 413 降档重提在进入不可重提窗口后立即关闭且不得由产物 GET 失败触发。
- 新增或改动媒体创建入口时，在公开创建入口断言模拟出站 HTTP/SDK 的实际创建请求次数。

### 续跑已提交的任务按提交时冻结的上下文执行，新增调用前判定须区分新调用与续跑

续跑只取回已提交任务的远端结果，不发起新生成，但与新调用共用装配与请求链。给共用链路新增调用前拦截（如模型下线/停用）或按当下配置改写请求（如路径覆盖）时，由续跑入口显式声明调用性质（参考 `VideoLaneRequest.submitted_job` 与 `path_overrides.py`），按提交时冻结的身份与上下文判定，并补一条提交后配置或生命周期变化时的续跑用例。
