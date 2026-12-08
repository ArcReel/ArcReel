---
status: accepted
---

# 统一 API 供应商体系、厂商方案分组与双平面计费

ArcReel 1.0.0 在多智能体引擎体系（[ADR 0135](0135-multi-agent-engine-runtime-and-connection-abstraction.md)）之上，将原分立的「普通供应商」与「智能体上游 API 密钥接入」合并为单一通用的 API 供应商体系，同时服务媒体/文本流水线与 ArcReel Agent；官方订阅 OAuth 登录与自定义本地 ACP 命令保留在独立的智能体接入层。同步退场 `ArcReel API` 预设，将其存量配置干净退化为普通自定义供应商。

## 规则

- **分层合并边界**：
  - **统一供应商（内置 + 自定义）**是全部 HTTP API 渠道的唯一事实源，覆盖文本、图片、视频、音频四类能力，并直接供 ArcReel Agent 选用。
  - **智能体接入（`agent_connections`）**彻底移除 `auth_mode="api_key"` 路径，仅保留两类显式分型的直连：`oauth`（官方订阅 OAuth 登录，含宿主状态目录、账号身份核验与额度窗口）与 `local_acp`（自定义本地 ACP 命令行智能体，不再混入订阅认证分支）。
- **扁平通道 ID 与注册表厂商分组**：
  - 持久化接口、模型目录（`arcreel-catalog`）、项目配置（`provider_id/model_id`）与账本继续以**扁平 `provider_id`** 标识可独立并存的内置通道：共 **14 家内置厂商组 / 21 条扁平通道**（既有 9 家厂商组叠加新增 5 家：`anthropic`、`deepseek`、`zhipu`、`moonshot`、`xiaomi`，以及按官方矩阵核实的独立方案通道如 `ark-agent-plan`、`ark-coding-plan`、`kimi-code`、`minimax-coding-plan`、`xiaomi-token-plan`、`zhipu-coding-plan` 等；保持 `gemini-aistudio` 与 `gemini-vertex` 拆分）。
  - 厂商聚合元数据（`vendor_id`、方案标签、默认 `billing_mode`、可选区域站点预设）收口到后端供应商注册表作为单一真相源，设置页按厂商折叠为单条目 + 二级接入方案，消除前端零散分组表。
  - 每个通道至多一套生效凭证，同一厂商的不同方案通道各自独立生效、绝不跨方案静默回退；`provider_credential` 与 `custom_provider` 开启不可复用自增主键（`sqlite_autoincrement=True`），SQLite 重建表迁移显式保留 `sqlite_sequence` 历史高水位，删建凭证不复用 ID。
- **单模型行多协议路由与 Agent 选型体验**：
  - 每个供应商模型保持单行记录、单一路径/条目绑定与主调用端点，额外声明可用 Agent 线协议路由与默认优先路由；内置通道的协议地址包维护在代码注册表而非同步 JSON 中。
  - Agent 选型器按「模型 × 凭证类型 × 线协议 × 驱动能力」过滤（如 `gemini-vertex` 在无服务账号驱动实现前不暴露给 Agent），并彻底移除 Claude 专属的 `haiku`/`sonnet`/`opus`/`subagent` 槽位与对话栏孤儿手填模型（第三方 Claude 路由自动将子档位对齐主模型，Anthropic 官方与订阅模式沿用引擎自身路由）。
  - 套餐方案的文本模型在非 Agent 流水线中不做硬拦截，仅展示克制的二级风险提示。
  - 交互参考 T3 Code：订阅 OAuth 与本地 ACP 主动展示智能体引擎类型；API 供应商模型默认按协议自动路由并隐藏底层引擎，仅在次级入口按需提供受支持引擎覆写。
- **双平面计费全面上提**：
  - `billing_mode`（`metered` / `subscription`）提升为内置凭证与自定义供应商的一等属性，取代 `ark-agent-plan` 靠 `multiplier=0` 归零的旧做法（自托管 ComfyUI 仍保留默认 `multiplier=0`）。
  - 无论 Agent 还是媒体/文本流水线，在 `subscription` 凭证下发起的调用均记 `cost_amount=NULL`、按目录价目表以固定倍率 `1` 写入估算的 `api_equivalent_cost`（已结算记录在使用记录表展示「套餐包含」，有可用估算时在第二行展示带约数标记的本币等价估算；套餐汇总卡片按币种单独统计并标明为估算值，实际以供应商账单为准），绝不计入现金参考费用汇总。
- **1.0.0 干净迁移与 `ArcReel API` 退场**：
  - 面向 `1.0.0` 正式版通过两步 Alembic 迁移（`e5f3b9a8c412` 新增凭证与自定义供应商 `billing_mode` 及不可复用自增主键；`f6a4c2d9e523` 完成 Agent 切流、双平面快照与 `ArcReel API` 退场）一次性收敛，不留双栈运行时兼容层；`alembic/env.py` 启用 `hide_parameters=True` 防止迁移异常泄露明文密钥，SQLite 端在 `f6a4c2d9e523` 首个 DDL 前显式开启 `BEGIN` 事务并保留 `sqlite_sequence` 高水位，确保失败原子回滚与幂等重试。
  - 移除 `arcreel` 预设、`is_recommended` 标记与静态图标，存量 `preset_id="arcreel"` 记录干净退化为普通自定义供应商（保留显示名、地址、密钥、模型、倍率与计费模式）。
  - 存量 `agent_connections(auth_mode="api_key")` 按归属迁入对应内置供应商通道凭证或自定义供应商（与已有生效凭证冲突时独立物化为自定义供应商，不覆盖或静默遮蔽既有生效凭证）；迁移前为历史 `api_calls` 的 `agent-<id>` 回填非敏感历史显示名，并将历史裸 `anthropic` 会话调用重标为 `legacy-anthropic` 以区分新内置 `anthropic` 供应商；原多引擎原生 CLI 状态目录改用不透明命名空间隔离防碰撞。

## Considered Options

- **将 OAuth 订阅与本地 ACP 也合并进供应商列表**：否决。订阅登录与本地 ACP 命令没有 API Key / Base URL / 模型目录语义，强塞进供应商会污染供应商与目录抽象。
- **用 `provider_id + profile_id` 二维联合键（如 `ark:agent-plan/model`）替换扁平 `provider_id`**：否决。会向全部配置表、模型引用解析器、`project.json` 迁移与目录格式注入双层主键与双分隔符复杂度，并与既有 `provider:media_type` 推荐键解析及 v0.40.0 目录读取冲突；注册表级 `vendor_id` 分组在保持低熵扁平主键的同时提供同等干净的单厂商二级方案体验。
- **同方案允许同时启用多套凭证并设默认/自动轮询**：否决。不做负载均衡时「多启用 + 默认」徒增冗余状态，且自动轮询会破坏 [ADR 0110](0110-asset-library-binding-confirmed-by-credential-digest.md) / [ADR 0113](0113-generation-selects-provider-assets-by-actual-inference-credential.md) 的素材库凭证绑定与异步任务归属。
- **为凭证表增加 `revision` 修订号并在原地改 Key 时作废既有会话**：否决。用户原地改 Key 的主要场景是密钥过期轮换，预期是会话继续可用而非报错重选；不可复用自增 ID 与会话持久化 `credential_id` 已足以隔离切凭证与删凭证场景。
- **单独维护 `1.0.0-rc` 目录发布 feed 与预发布版本门控**：否决。直接以 `1.0.0` 正式版发布并配合扁平增量目录结构，现有纯数字版本下限校验与发布流水线原生兼容，无需额外 feed 基础设施。

## Consequences

- 创作者配置一次厂商密钥即可同时驱动脚本、生图、生视频、配音与 ArcReel Agent，彻底消除重复配置与 `from_custom_provider_id` 单向拷贝债。
- 设置页「智能体」区收敛为 CLI 生命周期、OAuth 订阅/本地 ACP 直连与默认会话配置；API 渠道全归「供应商」区统一管理。
- 内嵌 Agent 的权限边界进一步收口至拒收统一/自定义供应商写操作与测试接口、系统文本试跑以及全部 `/assistant/*` 会话控制面与审批路由（见 [ADR 0069](0069-embedded-agent-http-api-access.md)），同时保持 `adapt-custom-endpoint` 的端点适配工作流不受影响。
