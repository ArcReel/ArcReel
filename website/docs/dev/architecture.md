---
id: architecture
title: 架构说明
description: 了解 ArcReel 的前端、后端、Agent 运行时与生成队列的模块边界和扩展入口。
sidebar_position: 1
---

# 架构说明 {#architecture}

本文面向 ArcReel 贡献者，说明系统的分层边界、数据模型、生成队列与扩展入口。本地开发环境与测试命令见[贡献指南](./contributing.md)。

## 系统分层 {#overview}

ArcReel 将原文、脚本、资产、分镜与剪辑组织为可审核的生产流水线，每一步都保留可编辑产物。供应商调用、计费估算与失败恢复独立于创作阶段运行。

```mermaid
flowchart TB
    CREATOR["创作者"] --> UI["React 工作台"]
    UI --> API["FastAPI · REST / SSE"]
    EXTERNAL["外部 Agent"] --> MCP["远程 MCP"]
    API --> AGENT["内嵌 Agent 运行时"]
    AGENT --> TOOLS["Agent 工具声明"]
    MCP --> TOOLS
    API --> SERVICES["应用服务"]
    TOOLS --> SERVICES
    SERVICES --> CORE["核心库 · 项目、产物与计费"]
    SERVICES --> QUEUE["生成队列"]
    QUEUE --> CALLS["调用通道"]
    CORE --> FILES["项目数据与素材存储"]
    CORE --> DB["SQLite / PostgreSQL"]
    QUEUE --> DB
```

| 层 | 职责与代码入口 |
| --- | --- |
| `frontend/` | React SPA（入口 `frontend/src/main.tsx` 与 `frontend/src/router.tsx`），通过 REST 读写数据，通过 SSE 接收对话流与项目变更。 |
| `server/` | FastAPI 路由、应用服务、内嵌 Agent 运行时与远程 `/mcp` 端点。 |
| `lib/` | 项目、产物、生成队列、能力求值与存储基础设施。 |

### 核心库与服务端边界 {#core-server-boundary}

依赖方向单向由 `server/` 指向 `lib/`。领域规则与基础设施留在 `lib/`，HTTP 路由、SSE 与跨领域编排留在 `server/`。`pyproject.toml` 中的 `import-linter` 契约持续校验这条边界，禁止 `lib/` 反向依赖 HTTP 框架或服务端模块。

## 工作台与 API {#frontend-layer}

`server/routers/` 提供项目、任务、生成、剪辑与系统设置的 HTTP 入口。对话流与项目变更通过 SSE 推送，工作台收到事件后按影响范围增量刷新并跳过本窗口写入高亮。反向代理的 SSE 透传要求见[远程访问与 HTTPS](../ops/remote-access.md)。

`frontend/src/components/studio/` 按工作区和创作阶段组织组件，`frontend/src/stores/` 维护共享状态，任务与产物状态以服务端判定为准。

| 关注点 | 代码入口 |
| --- | --- |
| 页面外壳与导航 | `components/studio/shared/GlobalShell.tsx`、`components/studio/StudioWorkbench.tsx` 与 `components/studio/system-settings/` |
| 项目设置与文件回收 | `components/studio/settings/`（`useProjectSettingsEditor.tsx` 共用编辑单元）与 `components/studio/settings/files/` |
| 写后刷新与配置诊断 | `frontend/src/stores/projects-store.ts`、`frontend/src/actions/refreshAfterWrite.ts` 与 `frontend/src/stores/config-status-store.ts` |
| 分镜浏览与批量生成 | `components/studio/shots/`（`episode-shots.ts`、`shot-draft.ts`）与 `frontend/src/actions/generation.ts` |

项目首屏优先调用 `GET /api/v1/projects/{name}/workspace` 获取账本、分集摘要与资产指纹，单集脚本正文和资产详情按需读取，服务层通过 `RequestCoalescer` 合并并发在途只读请求。所有脚本、原文与时间线写入都在项目或时间线写锁内校验修订号，版本冲突返回 HTTP 409，避免跨窗口或 Agent 并发覆盖。

### 联合图切分与沿用旧图 {#grid-and-image-review}

工作台通过 `GET /grids?review_episode=1` 查询第 1 集待审阅的联合图。该列表与批量估算共用产物清单，只包含已完成且可用的未切分联合图。省略参数时返回全部记录。

在工作台审阅联合图时，`GET /grids/{grid_id}/preview` 返回 PNG，并在 `X-ArcReel-SHA256` 响应头中提供该图片的 SHA-256 摘要。工作台确认切分时将摘要作为 `expected_sha256` 发送到 `POST /grids/{grid_id}/split`。服务端用实际切分的图片快照核对摘要。图片内容不一致、该版已切分、清单登记失效或本集已删除全部成员时，服务端返回 HTTP 409，保留原有分镜图和版本。省略该字段时仍切分当前联合图。

工作台在分镜舞台展示整张联合图。切分接口和 MCP 工具 `split_grids` 都按整张图处理，为脚本中仍存在的所有对应镜头新增分镜图版本。工具通过 `grid_ids` 指定联合图。「不采用」调用 `DELETE /grids/{grid_id}`，将未切分的联合图及其版本移入项目回收站。

每格只取本镜起始画面的提示词，视频提示词不参与时效判断。切分后可单镜重新生成，或通过图片编辑任务 `image_edit` 以当前分镜图为底图生成新版本，保留原提示词。

设定图状态行和镜头状态的 `storyboard_stale_diff` 都提供变更原因 `reasons`、生成时与当前已保存的文本 `previous_text` 和 `current_text`，以及图片快照 `snapshot`。工作台在卡片顶部的状态栏内展开词句差异和快照。沿用旧图时用 `keep_token` 校验当前版本和依据，任一变化后须重读。认可保留原始生成记录。手动换版和「沿用旧图」都会写入 `manual_selection_at`，防止后台择优覆盖作者的选择。

修改资产或剧本时，可在 MCP 工具 `upsert_project_assets` 和 `patch_episode_script` 中传入 `keep_existing_images: true`，沿用受影响的图片。通过 REST 修改资产条目或衍生资产的描述时，两个 `PATCH` 接口也支持该参数。

单独沿用设定图时，从 `GET .../asset-sheets/status` 或 `get_asset_sheet_status` 取得同一行的 `unit_id` 和 `keep_token`，提交给 `POST .../asset-sheets/keep` 或 `keep_asset_sheet`。单独沿用分镜图时，从 `GET .../episodes/{episode}/shot-status` 读取 `storyboard_stale_diff.keep_token`，与 `episode_id` 和 `unit_id` 一起提交给 `POST .../storyboards/keep`。

### 编辑单元与离开拦截 {#edit-unit-and-leave-guard}

`components/shared/edit-unit/useEditUnit` 统一管理表单的已保存快照、未保存脏态与提交状态，`LeaveGuardProvider` 在切换路由或工作区前拦截未保存改动。即时生效的操作独立于编辑单元之外。

### 移动端布局与触控约定 {#mobile-layout-contract}

桌面与移动共用同一套路由、状态投影与组件树，不拆双端页面：

- **单一断点**：JS（`MOBILE_BREAKPOINT_PX`、`planStudioLayout`）与 CSS（`--breakpoint-md`、`@media (width < 768px)`）统一以 `768px` 为界，移动端工作台进入 `mode: "mobile"` 且舞台占满全宽。
- **互斥浮层**：工作台侧栏、检查器、素材箱与 Agent 面板通过 `useStudioStore` 的 `mobileOverlay` 保持互斥并复用 `MobileSheet`；新增移动浮层必须接入该模型或 `Dialog`，避免自建分散布尔值。
- **触控与手势**：悬停才显露的操作必须限定在 `@media (hover: hover) and (pointer: fine)` 下（由 ESLint `arcreel/no-ungated-hover-reveal` 静态拦截）；排序统一走带 `TouchSensor` 的 `SortableList` 或提供点击入口；画布与时间线须区分原生滚动与精确拖拽的 `touch-action`。
- **回归护栏**：`frontend/e2e/live/mobile-smoke.spec.ts` 在 `390×844` 触控视口校验核心路径零横向溢出、零浮层裁切、全宽舞台与通知回跳抽屉。

## Agent 运行时 {#agent-runtime}

内嵌 Agent 通过 `server/agent_runtime/` 的统一驱动接口运行 Claude Code、Codex、Pi 与共享 ACP 引擎，设计决策见 [ADR 0017](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0017-engine-and-session-binding.md) 与 [ADR 0019](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0019-tool-risk-and-authorization.md)。

| 能力 | 入口与契约 |
| --- | --- |
| 工具声明与双宿主共享 | `server/agent_toolset/` 单源声明工具契约与风险级别，内嵌回环 MCP（`server/mcp/session_mcp.py`）与外部 `/mcp` 共享同一套声明与异步批次句柄。见 [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md) 与 [ADR 0027](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0027-agent-host-trust.md)。 |
| 会话串行与完成唤醒 | `keyed_locks.py` 串行化单会话内的消息、切模、分支与自主唤醒；异步批次通过持久化对账确保任务完成后可靠唤醒。见 [ADR 0018](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0018-conversation-delivery.md)。 |
| 单层委派 | 回环 MCP 的 `delegate_task` 仅向主会话开放，子会话继承父会话的连接、模型与权限上限。 |
| 便携记忆 | 全局记忆落在 `users/<user_id>/memory-facts.json`，项目记忆落在 `.arcreel/memory-facts.json`，按作用域加锁并原子写入。见 [ADR 0020](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0020-portable-agent-context.md)。 |

所有项目共用 `agent_runtime_profile/AGENTS.md`。`lib/agent/skill_files.py` 按「项目启用 → 全局 → 内置」优先级解析技能，`lib/agent/profile_manifest.py` 将生效技能同步到 `.agents/skills/` 并维护 Claude Code 链接与 `CLAUDE.md` 桥接。

`agent_runtime_profile/.agents/skills/` 维护 6 个内置创作与适配技能（`generate-script`、`generate-assets`、`generate-storyboard`、`edit-video`、`skill-creator`、`adapt-custom-endpoint`）。发布新版时，`.github/workflows/sync-public-skills.yml` 会将这 6 个内置技能连同 `skills/setup-arcreel-skills/` 共 7 个技能同步到公开镜像 `ArcReel/skills`。修改内置技能后运行 `uv run python scripts/lint_agent_runtime_profile.py` 校验工具名、链接与评测集。

### 媒体评估工具 {#evaluate-media}

两个 MCP 宿主仅在生效的决策模型支持图片或视频输入时提供只读工具 `evaluate_media`。工具发现读取缓存的生效模型。配置变更后，订阅客户端收到 `notifications/tools/list_changed` 时应刷新列表，其他客户端可重新调用 `tools/list`。输入结构随可用模态和题型变化。

传入最多 32 个 `targets`（`target` 或 `material`）、可选共享上下文 `context` 和按问题名组织的 `questions`。每题填写 `instructions` 和 `kind`，题型可为 `binary`、带 `choices` 的 `choice` 或带有序 `levels` 的 `score`。外部客户端还须传 `project`。`evaluation.items` 按目标返回各题答案和本地视频检测信号。账本记录一次 `media_evaluation` 调用。

生成结果保存后立即释放生成并发名额。`PostGenerationCoordinator` 在后台评估各版本，待同组任务和评估结束后择优。每版自动评估在同一次请求中提交评分和独立的是非题（`BinaryQuestion`，端点类型为 `noul`）。原生视频按约 1 秒的窗口检查画面。模型看不到本地检测结论。系统结合模型回答、FFmpeg 检测结果和帧显示时间戳（PTS）确定安全出点。用切点定位前，须通过 `before_cut_intact` 确认切点前画面完好、之后持续异常。联系表只筛查画面，不能核验台词或给出建议出点。

单目标和多候选批次都从最后一项任务结束起共用 8 秒等待时间。到期只结束等待，后台工作继续。唤醒时重读 `generation_result.items[]` 对应的版本与状态。若 `evaluation_state` 或 `selection_state` 为 `pending`，稍后用 `list_resource_versions` 免费读取已保存的 `evaluation`，无需再次调用 `evaluate_media`。待定或已忽略（`dismissed=true`）的建议不返回 `recommended_out_sec`。

工作台用 `MediaInspectionCard` 显示版本的质检提示条。资产页将提示条放在设定图预览或造型缩略图下方。分镜舞台按预览模式在画面下方显示分镜图或视频的提示，对照时分别标明媒体类型。从剪辑打开的提示词弹窗保留质检提示，方便就地复查。

剪辑阶段按片段的视频版本匹配提示，在「剪辑范围」的入点、出点和定格下方显示提示条。若片段出点等于或早于建议切点，总览和片段检查器都隐藏该片段的尾段异常提示。若入点等于或晚于建议切点，检查器只显示提示。仅当建议切点严格位于入出点之间时，检查器才提供 `SetTrim` 裁尾操作，沿用时间线的修订检查、撤销与重做。

对镜头视频执行 `split` 或 `set_trim` 时可传 `expected_video_version`。采用建议时，`set_trim` 必须传评估版本号和 `use_recommended_out=true`，保留 `trim.source_in`，把 `trim.source_out` 收紧到建议值。遇到 409（`video_version_conflict` 或 `recommendation_conflict`），重读 `get_timeline` 和 `list_resource_versions`。只有点「忽略」才会在所有阶段隐藏该版本的提示。

## 项目数据与素材 {#project-and-asset-model}

`lib/infra/data_root_layout.py` 是数据根目录布局的唯一来源。每个项目目录包含 `project.json`、原文、脚本、素材索引与产物目录。

- **素材身份与存储解耦**：项目和资产记录引用素材身份，实际字节由本地存储或 S3 兼容对象存储保管，供应商素材库关联绑定到具体内容版本。迁移存储位置不改变内容身份和产物时效。见 [ADR 0021](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0021-material-retention.md)、[ADR 0022](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0022-provider-asset-scope.md) 与 [ADR 0023](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0023-portable-projects.md)。
- **实例库与项目版本库分离**：`lib/db/` 通过 SQLAlchemy 异步 ORM 与 Alembic 管理账号、凭证、任务和用量（支持 SQLite 与 PostgreSQL，见[部署与运维](../ops/deployment.md)与[迁移到 PostgreSQL](../ops/migrate-to-postgres.md)）。`lib/artifacts/` 将每个项目的版本历史独立保存在项目目录的 `versions/history.sqlite3`（WAL 模式）中，导出项目 ZIP 时转换为逻辑 `versions/versions.json`，不打包活动数据库文件。见 [ADR 0012](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0012-artifact-selection-and-currency.md)。

## 生成队列与供应商抽象 {#generation-queue}

`lib/generation/` 持久化生成任务并按供应商和媒体类型调度并发，本地 FFmpeg 渲染串行执行。Web 与 MCP 共用同一条「只读估价（`generation/estimate`）→ 准入校验与入队（`generation/submit`）→ 批次句柄与任务回执」流水线，并通过资产准入锁协调并发写入。详见 [ADR 0009](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0009-action-admission.md) 与 [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md)。

### 供应商分层 {#provider-abstraction}

跨媒体能力求值与调用通道装配组织为单向分层，并由 `import-linter` 守护：

| 模块 | 职责 |
| --- | --- |
| `lib/capabilities/` | 纯能力内核，依据模型目录、端点协议边界与能力覆盖输出不可变能力快照，不依赖配置、数据库或网络。 |
| `lib/config/` | 底层全局与项目设置、凭证和偏好读取。 |
| `lib/backends/` 与 `lib/custom_provider/` | 定义文本、图像、视频、音频和决策的调用通道协议、内置与自定义调用端点描述、端点定义独立解码及设置视图。 |
| `lib/video_runtime/` | 装配供应商通道、单模型连通性探测与视频任务续查。 |

设计背景见 [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md) 与 [ADR 0015](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0015-request-capabilities.md)，上游接口参考见 [docs/api-docs](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs)。

### 取消、恢复与费用 {#cancellation-and-cost}

用户可取消排队中的任务，客户端断连不中止在途任务。收到停机信号时，服务停止领取新任务、结束 SSE 流并在宽限期内等待短时任务和常驻 Agent 退出。重启后，`lib/generation/restart_recovery.py` 会依据原调用检查点自动续查已提交供应商的视频任务，避免重复扣费，其余中断任务标记为失败。见 [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md)。

调用通道与 Harness 按实际请求上报用量，系统结合模型目录价目表估算按量费用，订阅内调用不计入金额。见 [ADR 0016](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0016-usage-and-api-estimates.md)。

## 剪辑与导出 {#video-composition-and-export}

每集支持多条独立时间线，每次编辑在写锁内核对修订基线并保存快照。预览、分镜预演、成片与剪映草稿共用同一套时间安排计算（`place_timeline`），视频与预演渲染共用 `lib/final_cut/` 的 FFmpeg 管线。见 [ADR 0007](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0007-independent-timeline-revisions.md)、[ADR 0008](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0008-shared-playback-schedule.md) 与[剪映草稿导出](../guide/jianying-export.md)。

## 访问控制与信任边界 {#sandbox-and-security}

Web 工作台使用用户名密码登录并签发 JWT，外部 Agent 使用可撤销的 `arc-` 访问令牌访问 `/mcp`。内嵌会话提供四档权限控制，工具风险由服务端声明，子会话权限不超过父会话。完整边界见 [ADR 0001](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0001-project-write-boundary.md)、[threat-model.md](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md) 与[会话权限](../guide/agent-engines.md#permissions)。

## 扩展入口 {#related-docs}

着手改动前，先核对 [GLOSSARY.md](https://github.com/ArcReel/ArcReel/blob/main/GLOSSARY.md) 与 [docs/adr/](https://github.com/ArcReel/ArcReel/tree/main/docs/adr)。

### 添加供应商 {#extend-provider}

1. 在 [docs/api-docs](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs) 记录官方协议与现有调用入口。
2. 在 `lib/backends/` 或端点定义中实现鉴权、请求构造、结果解析、错误映射，以及异步任务的轮询和续查语义。
3. 在官方模型目录仓库维护模型条目、能力声明与价目表，发版流程会自动同步并校验内置端点集合。见 [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md)。
4. 补齐能力求值、用量上报、失败路径测试与[供应商配置文档](../guide/providers.md)。

### 添加工作流阶段 {#extend-workflow-stage}

先明确该阶段可从项目状态核验的输入、完成条件与产物，确定人工确认、计费准入与版本历史规则后，依次在 `lib/` 实现领域逻辑、在 `server/` 暴露服务与工具，再接入前端工作台与对应创作技能，并沿[创作流程](../guide/workflows.md)验证全链路体验。
