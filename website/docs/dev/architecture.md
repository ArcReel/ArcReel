---
id: architecture
title: 架构说明
sidebar_position: 1
---

# 架构说明 {#architecture}

本文面向 ArcReel 贡献者，介绍系统的模块边界、数据流向与扩展入口。本地开发环境搭建与测试步骤见[贡献指南](./contributing.md)。

## 系统边界 {#overview}

ArcReel 将素材、脚本、生成和剪辑组织成一条可审核的创作流程，每个阶段都保留可继续编辑的结果；外部生成的供应商、计费与失败恢复则独立于创作流程之外。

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

| 层 | 入口与职责 |
| --- | --- |
| `frontend/` | React 工作台，通过 REST 读写项目与配置，通过 SSE 接收对话消息及项目变更通知。 |
| `server/` | 装配 HTTP 服务、内嵌 Agent 与远程 MCP，并协调跨领域的业务用例。 |
| `lib/` | 承载项目、产物与任务等领域规则，并提供数据库、素材存储及供应商调用等基础设施能力。 |

### 核心库与服务端的分界 {#core-server-boundary}

依赖方向由 `server/` 指向 `lib/`：领域逻辑和基础设施留在核心库，HTTP 路由、SDK、SSE 和用例编排留在服务端。简单路由可直接调用核心库，多入口共用或需要协调事务与补偿的用例则由应用服务承接。`pyproject.toml` 的 import-linter 契约检查这条依赖方向以及核心库与 HTTP 框架的隔离。

## 工作台与 API {#frontend-layer}

`server/routers/` 提供项目、任务与设置相关的 HTTP 入口。对话 SSE 用于流式返回 Agent 回复，项目事件 SSE 用于通知工作台重新拉取项目数据；任务查询接口与活跃任务快照提供执行进度，并支持刷新、断线重连与跨项目视图恢复展示。代理配置详见[反向代理与 HTTPS](../ops/deployment.md#reverse-proxy-and-https)。

`frontend/src/components` 按页面和工作区组织界面组件，`frontend/src/stores` 维护跨界面的共享状态。任务与产物的状态统一由后端判定。

| 改动对象 | 入口 |
| --- | --- |
| 页面布局和滚动 | 大厅、资产库和全局设置共用 `components/studio/shared/GlobalShell.tsx` 中的常驻顶栏，设置分区与保存栏由 `components/studio/system-settings/` 管理，项目工作台由 `components/studio/StudioWorkbench.tsx` 管理 |
| 设置页深链和返回目标 | 项目设置挂在 `/app/studio/:project/settings?tab=`，由 `components/studio/settings/` 渲染基础、风格、模型、配音、项目记忆、文件与备份六部分，四个表单分区共用 `components/studio/settings/useProjectSettingsEditor.tsx` 的编辑单元；侧栏「返回工作台」回到本机记下的同一项目最近工作台位置。本地存储不可用时，返回地址仅保留在内存中，刷新项目设置后从当前项目入口返回。全局设置的深链与返回目标见 `frontend/src/app-routes.ts` 与 `components/studio/shared/return-to.ts`，项目文件与回收站组件在 `components/studio/settings/files/`，旧的项目 `/files` 地址只做重定向 |
| 项目刷新和配置问题 | `frontend/src/stores/projects-store.ts` 负责合并刷新，写入操作后通过 `components/canvas/shared/refreshAfterWrite.ts` 触发刷新；`frontend/src/stores/config-status-store.ts` 按设置分区提供配置问题状态。 |
| 工作台「分镜」阶段 | `components/studio/shots/`：`episode-shots.ts` 提供当前集的镜头读模型、修订号与浏览状态（筛选、全集网格、勾选），胶片条、检查器、全集网格和查看器共用；`shot-draft.ts` 按项目、集、镜号保存单镜草稿，同镜修订冲突时保留草稿，作者采用最新版后只提交仍有差异的字段。付费按钮与批量清单共用 `generation/estimate`，提交只经 `actions/generation.ts` 入队，估价与逐项回执文案在 `components/shared/generation/generation-text.ts`。 |

工作台首屏接口 `GET /api/v1/projects/{name}/workspace` 返回项目账本、逐集摘要和资产指纹。摘要采用 `currency: "registered"` 口径，按产物清单登记与文件在场统计可用产物，单独报告待重新规划的视频单元数，不返回各集脚本正文，也不做全项目产物时效比对或全项目脚本衍生引用扫描；单集脚本与资产图时效由相应详情接口按需读取。旧项目详情接口 `GET /api/v1/projects/{name}` 在过渡期保留兼容，仍返回全项目脚本正文、按生成依据逐件核验（`verified`）的摘要计数与全项目衍生引用标注；在大项目上开销显著高于 `/workspace`，新调用方应优先使用 `/workspace` 配合单集与资产按需接口。直接打开分集页时，工作台并行读取项目账本和该集的默认脚本。脚本请求携带 `X-ArcReel-Optional-Read: 1` 时，文件缺失返回 HTTP 200 和 JSON `null`；普通读取缺失文件返回 404。为避免订阅建立前的跨会话写入遗漏，首屏请求可用 `X-ArcReel-Script-Version: include` 同时获取文件标识；同时携带可选读取头且文件缺失时，标识为 `missing`。事件流请求携带 `X-ArcReel-Active-Episode` 时，首个 `snapshot.episode_script` 返回对应集号、绑定文件名和文件标识。工作台核对标识后才使用推测读取的正文。订阅迟到时，`X-ArcReel-Script-Version: only` 只查询目标文件标识。资产页可用 `asset-sheets/status?include=appearances` 查询按播出顺序和脚本顺序排列的出场镜头及造型引用。脚本读取不完整时，`appearances` 为 `null`，未找到引用的造型返回 `referenced: null`。

项目设置先保存故事设定，再保存画幅等其他设置。`PATCH /api/v1/projects/{name}/overview` 在同一次写入中返回完整的 `overview` 和项目的 `updated_at`。若后续刷新失败，编辑器用这个时间和工作区快照的 `project.metadata.updated_at` 判断先后，保留较新的故事设定。放弃未保存的修改时，已确认的设置仍然有效。

若项目有已完成、非空且未确认的升级报告，`/workspace` 在顶层返回 `migration_report`，精简和按集读取也遵循这一约定。报告与 `project` 分开保存。确认时向 `POST /api/v1/projects/{name}/migration-report/acknowledge` 原样提交读到的 `migrated_at`。若返回 `acknowledged: false`，重新读取工作台，核对报告是否已更新或已确认。

工作台每个页面实例生成独立的窗口标识，写入时通过 `X-ArcReel-Window-Id` 发送。项目 SSE 的 `changes` 事件用 `origin.kind` 区分工作台（`webui`，可带 `window_id`）、Agent（`agent`，含 `session_id`）、外部 MCP（`mcp`）和后台任务（`worker`，可带 `task_id`）。无法确定唯一来源时使用 `unknown`。每项变更可通过 `fields` 列出变化字段，通过 `target` 携带项目内的对象类型、稳定 ID 和可选版本。镜头用 `shot_id` 定位，镜号仅供显示。工作台按影响范围刷新，跳过本窗口写入的变更通知。后台更新保留当前视图和选中项，用户点击通知后才打开目标。

工作台收到任务终态事件后，用 `POST /api/v1/projects/{name}/generation/batches` 查询任务关联的生成批次。请求体 `{"task_ids":["…"]}` 最多包含 200 个任务 ID。接口仅返回当前用户在该项目中的批次，包含提交状态、完成标志、逐目标统计和关联任务的成员。一个任务可对应多镜，也可以被多个批次复用。工作台按生成批次的 `batch_id` 合并通知。项目事件中的同名字段只标识一次广播。工作台提交的联合图任务在批次成员的 `task.origin_window_id` 中保留最初发起的窗口标识。复用任务不会改变这个标识。多个批次共用同一联合图任务时，工作台对该任务的每个目标只提示一次改动，各批次仍分别通知完成。发起窗口仍接收完成通知，但不显示自己的改动高亮。旧版任务没有关联批次时，工作台按项目事件中的目标提示改动。重连后，任务快照用于补查断线期间结束的任务。

单集变更时，客户端通过可重复的 `episodes` 查询参数读取指定集。响应中的 `project.episodes` 仍是完整分集清单，`summary.episodes` 与 `asset_fingerprints` 仅覆盖指定集，`summary.episodes_summary` 为 `null`，客户端合并摘要行后重新统计全项目进度。冷开工作台首页时，客户端可先带 `include_episodes=false` 请求首页轻量快照，只读取项目账本、项目级资产计数与广告模式商品图指纹，跳过逐集摘要与全量媒体指纹扫描，待后台全量 `/workspace` 返回后再补齐分集摘要；`include_episodes=false` 不能与 `episodes` 同时传入（否则返回 HTTP 400）。

可见条目通过 `POST /api/v1/projects/{name}/item-locations` 批量定位。请求体 `{"item_ids":["E2S01","S01"]}` 最多含 200 个 ID。响应的 `items` 按请求顺序返回。仅 `found` 返回从 1 开始的 `position`，`deleted`、`ambiguous` 和 `unloaded` 的 `position` 均为 `null`。索引尚未加载时，已存在条目也可能返回 `unloaded` 且 `position` 为 `null`；该接口只查询现有索引，重复调用不会建立索引，客户端待项目事件快照就绪后重新查询仍可见的条目。

从 `/` 或 `/app` 进入 `/app/studio` 大厅。项目工作台使用 `/app/studio/:project/episodes/:episode/:stage`，阶段为 `script`、`shots` 或 `edit`，项目级原文与资产分别使用 `/app/studio/:project/source` 和 `/app/studio/:project/assets`。旧书签和会话链接由 `utils/app-link.ts` 转换，共用 `components/studio/studio-location.ts` 的定位规则。审片链接中，`edit?tl=…&t=…` 按整条时间线的秒数定位，`shots?shot=…&preview=video&t=…` 按单镜视频的秒数定位。

旧剪辑链接指定了时间线和片段时，若 `t` 落在该片段内，就保留精确时间，否则定位到片段起点。找不到时间线或片段时，仍使用有效的 `t`。没有有效时间的旧片段链接转换时会加上 `preview=clip`，以区别于 Studio 中仅表示选中的 `tl` 和 `clip`。

工作台通过 `GET /api/v1/projects/{name}/pending-items` 读取待处理清单。内嵌 Agent 和外部 MCP 客户端通过 `get_project_context` 读取项目概览、资产摘要和同一份 `pending_items`。服务端按脚本、资产、分镜、剪辑排序。每项包含所属阶段、原因、建议动作和定位目标。镜号只供显示，缺稿等分集事项的镜号为 `null`。这些建议不影响保存。

内嵌会话用原生工具读取项目文件，只有外部宿主提供 `list_project_files`、`read_project_file`、`list_projects` 和 `create_project`。内嵌会话只在当前项目升级失败时提供 `retry_project_migration`。两种宿主都可用 `get_project_context(section="project", detail="full")` 读取完整项目账本，通过 `get_episode_script` 读取正式脚本与修订号。`patch_episode_script` 按该修订号原子提交操作。分集规划和剪辑新建分别检查自己的输入。

`upload_source` 只登记原文。`read_source_window` 按文件内绝对 Unicode 码点偏移读取当前待切文件，翻页传回 `revision` 和 `next_cursor` 作为 `offset`。`cut_episodes` 使用同一 `revision` 和递增的 `cuts[].end`，从第一段未切原文起连续切出各集。终点为文件内绝对偏移，不含该字符。整批在项目锁内提交。

`patch_episode_script` 的 `append` 按数组顺序追加镜头。仅无稿首批允许省略 `base_revision` 或传 0。后续传 `get_episode_script` 返回的整数 `revision`。先登记引用的资产和造型，缺失时整批拒绝。整集覆盖用单独的 `replace` 操作，按删除覆盖风险授权。

本集原文由 `GET /episodes/{episode}/source` 或 `get_episode_source` 返回。`PUT` 同一路径或调用 `edit_source_text` 时，整段 `text`、局部 `replacements` 与类型 `source_kind` 都要携带实际读取的 `revision`。服务端在项目锁内核对，过期时 Web 返回 409。原文只存当前稿，和正式脚本各用自己的修订标识。`GET /whole-source` 没有整本原文时返回 `null`。还有余段时返回 `exhausted: false`、下一份余段和切分基线。全部切完后只返回 `exhausted: true` 和只读全文 `text`，多个文件按导入顺序用空行分隔。手动 `POST /whole-source/cut` 在 `revision` 对应的余段上按 Unicode 码点指定不含终点的 `end`。Agent 续切也在同一锁内核对进度并追加新集。

单集脚本的修订号是递增的正整数。项目接口以 `/api/v1/projects/{name}` 为前缀。`GET /scripts/{file}` 返回正文和 `revision`。`POST /script-edits` 将实际读到的编号作为 `expected_revision`，单镜接口和 MCP 使用 `base_revision`。写锁内核对镜号和插入位置，省略 `after_id` 或传 `null` 都插在开头。不同镜头的修改可以并发提交。修改后又改回原文也算改动。冲突时 HTTP 返回 409，整批不写入，响应中的 `revision` 和 `changes` 用于核对变更。

`GET /scripts/{file}/history` 和 `get_episode_script(history=true)` 返回修订列表。传 `revision` 可读取对应的完整快照。单独提交 `undo` 或 `restore` 时，操作中的 `revision` 指定目标版本。整版恢复要求基准仍是最新版。每集保留最近 200 版，另保留迁入的历史、恢复过的来源版本和在途任务仍引用的版本。

辅助任务共用系统设置 `text_generation_model`。空值按轻量 HTTP 模型、其他 HTTP 模型、已连接 Agent 的顺序尝试。指定 `http:<provider_id>/<model_id>` 或 `agent:<agent_id>[:<model_id>]` 时优先尝试该目标。Agent 在临时目录执行单轮探测，不挂载 MCP。分集会话在创建时把 `episode_id` 存入 `handoff_metadata_json`，不依赖进程驻留状态。

`workspace` 和旧 `GET /api/v1/projects/{name}` 在服务层共用 `RequestCoalescer` 合并在途只读请求：同一键同时最多保持 1 个执行位和 1 个等待位，并发请求共享未本地化的领域快照，仅在 HTTP 边界按请求语言渲染，不做跨请求结果缓存。

### 编辑单元与离开拦截 {#edit-unit-and-leave-guard}

`components/shared/edit-unit/useEditUnit` 管理已保存内容、未保存修改和保存结果。离开页面时由 `LeaveGuardProvider` 统一处理未保存修改，即时操作独立于编辑单元的保存。

表单的保存栏置于页面外壳或详情栏的底部，画布的未保存修改提示置于所属内容下方。

## Agent Runtime {#agent-runtime}

内嵌 Agent 通过 `server/agent_runtime/` 的统一驱动接口运行。Harness 执行对话，ArcReel 负责委派和权限检查。参见 [ADR 0017](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0017-engine-and-session-binding.md)、[ADR 0019](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0019-tool-risk-and-authorization.md)。

| 职责 | 入口 |
| --- | --- |
| 读写项目、提交任务、记忆检索与导出 | `server/agent_toolset/` 统一声明工具契约与自解释错误，内嵌会话级回环 MCP（`server/mcp/session_mcp.py`）与外部 `/mcp` 从同一份声明注册工具，长任务双宿主一律异步提交并返回批次句柄。[ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md)、[ADR 0027](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0027-agent-host-trust.md) |
| 项目状态与下一步 | 工作台和 Agent 按同一份项目事实判断待处理事项。参见 [ADR 0009](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0009-action-admission.md)。 |
| 创作技能 | `agent_runtime_profile/.agents/skills/` 维护共享的创作方法和判断标准，发布到 `ArcReel/skills` 供外部 Agent 使用。 |
| 单层委派 | 回环 MCP 的 `delegate_task` 只向主会话开放。子会话继承父会话的连接、模型与权限上限。 |
| 会话串行化与持久化完成唤醒 | 每会话按 `keyed_locks.py` 串行化用户消息、配置切换、分支与自主唤醒；异步批次通过 `submission_state` 与 `wakeup_delivery` 持久化唤醒对账。[ADR 0018](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0018-conversation-delivery.md) |
| 全局和项目记忆 | 按作用域加锁并原子写入 `users/<user_id>/memory-facts.json` 和 `.arcreel/memory-facts.json`，直接检索条目。首次快照记录旧 Markdown 的导入结果。调用 `/clear` 会清空该作用域的条目和旧文件，保留开关设置和空快照，防止恢复的旧文件被再次导入。 [ADR 0020](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0020-portable-agent-context.md) |

所有项目共用 `agent_runtime_profile/AGENTS.md`。`server/agent_runtime/session_models.py` 根据当前创作类型和生成方式注入对应的镜头结构。项目 Agent 使用同一组工具分集、登记资产、分批写稿、审片和导出。`SessionPermissions` 限定[会话权限档位](../guide/agent-engines.md#session-permissions)，混合操作按请求中最高风险审批。创作技能不另设审批流程。

`lib/agent/skill_files.py` 从内置目录、实例的 `global_skills/` 和项目的 `.arcreel/skills/` 读取技能。同名时，启用的项目版本优先，其次是全局和内置版本。`lib/agent/profile_manifest.py` 将生效版本同步到 `.agents/skills/`，保留本地改写，为 Claude Code 创建链接或 NTFS 目录联接及 `@AGENTS.md` 桥接。项目根目录的 `skills-lock.json` 与 `npx skills` 互通。项目备份保存受管项目技能和来源锁，导入时重建运行副本。参见 [ADR 0020](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0020-portable-agent-context.md)。

[市场](../guide/market.md#browse-entries)通过索引分发技能目录，安装时校验文件清单和摘要。市场安装与 GitHub、ZIP 导入共用技能管理入口。公开的 `ArcReel/skills` 镜像另由 `sync-public-skills.yml` 按发行标签重建，包含五个内置技能和 `skills/setup-arcreel-skills/`。在主仓 `skills/` 维护镜像说明和插件清单。改动内置技能后运行 `uv run python scripts/lint_agent_runtime_profile.py` 核对链接、工具名和评测集。

## 项目数据与素材 {#project-and-asset-model}

每个项目目录中都包含 `project.json`，以及源文件、脚本、版本记录和各类产物。`lib/infra/data_root_layout.py` 定义了数据根目录下项目、全局资产库、用户记忆等数据的存放路径。备份与恢复范围见[部署与运维](../ops/deployment.md)。

项目引用素材身份，实际字节由素材存储保管；供应商素材关联则属于具体内容版本。因此，仅改变存储位置时，内容身份和产物时效都会保持不变。参见 [ADR 0021](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0021-material-retention.md)、[ADR 0022](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0022-provider-asset-scope.md)、[ADR 0023](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0023-portable-projects.md)。

项目素材由 `materials/index.json` 登记。完整备份和仅当前版本备份都包含全部项目素材。全局素材由实例数据库的 `global_materials` 表登记。跨范围复制会分配独立的素材 ID 和内容版本 ID。项目素材删除后可从项目回收站恢复。素材来源列表只读，保存为素材后可独立管理副本。

`lib/db/` 基于 SQLAlchemy 异步 ORM 保存运行时状态（如账号、凭证与任务），服务启动时会通过 Alembic 自动执行数据库升级。配置与迁移指引见[部署与运维](../ops/deployment.md)和[数据库迁移指南](../ops/migrate-to-postgres.md)。

`lib/artifacts/` 管理版本记录、当前版本和产物登记。自项目结构 v21 起，各项目的版本历史保存在项目目录内的 `versions/history.sqlite3`（SQLite WAL 模式）中，与实例级 SQLite 或 PostgreSQL 数据库隔离；项目 ZIP 归档仍通过逻辑 `versions/versions.json` 交换版本记录，导出时从版本库一致快照生成 JSON，导入时在暂存区重建版本库，不打包活动数据库或 `-wal`、`-shm` 文件。生成或导入的新版本可与历史版本比较，重新选择历史版本会更新当前内容。产物时效根据登记的生成依据判定。参见 [ADR 0012](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0012-artifact-selection-and-currency.md)。

## 请求、任务与费用 {#generation-queue}

`lib/generation/` 负责持久化生成任务并调度执行。Worker 按供应商限制图像、视频和音频并发，本地渲染串行执行。旧版排队的文本任务在启动恢复时标记为失败。

Web 通过项目下的 `POST generation/estimate` 估算费用，通过 `POST generation/submit` 提交。MCP 对应 `estimate_generation` 和 `submit_generation`。传 `target` 选择设定图（`asset_sheets`）、分镜（`storyboards`）、局部编辑（`image_edits`）、配音（`narration_audio`）、视频（`videos` 或 `reference_videos`）或时间线补片（`timeline_missing_videos`）。自由生成（`free_image` 或 `free_video`）需提供 `prompt`，结果进入当前项目素材库。`count` 为每个目标的候选数（1 到 8）。同一提交重试时沿用 `client_request_id`。

- 单项（`single`）在 `unit_ids` 中指定一个目标。批量（`batch`）可以指定多个目标。分镜图和视频都要提供 `episode_id`。默认只补缺失，点名重做时传 `force: true`。分镜图批量可传 `storyboard_method: "grid"` 生成联合图，审阅后再切分。设定图批量不点名时覆盖全项目，传 `asset_type` 只覆盖这一类。
- 导出补片（`export`）用 `action: video` 和 `timeline_id` 估算。按片段列出 `gaps`，按镜头合并 `targets`。Web 提交还须传所读的 `revision` 和已确认的 `unit_ids`，只补仍缺视频的选中镜头。MCP 两项可选，省略时按最新修订和全部缺片镜头处理。提交时，剪法内已选且所有片段都已就绪的镜头，以及准入后、入队前退出补片范围的镜头，都会在 `skipped` 中返回 `unit_id` 和 `reason: "no_longer_missing"`。如果提交时读到视频过短等无法通过补片解决的缺口，回执为 `blocked`，`problem.params.clip_status` 说明片段状态。两种情况都不创建任务。

工作台通过 `GET /grids?review_episode=1` 查询第 1 集待审阅的联合图。该列表与批量估算共用产物清单，只包含已完成、尚未切分且仍可用的图片。省略参数时返回全部记录。

在工作台审阅联合图时，`GET /grids/{grid_id}/preview` 返回 PNG，并在 `X-ArcReel-SHA256` 响应头中提供该图片的 SHA-256 摘要。工作台确认切分时将摘要作为 `expected_sha256` 发送到 `POST /grids/{grid_id}/split`。服务端用实际切分的图片快照核对摘要。图片内容不一致、该版已经切分、清单登记失效或本集已删除全部成员时，服务端返回 HTTP 409，保留原有分镜图和版本。省略该字段时仍切分当前联合图。

估算只读，返回可执行的 `targets`（分镜图与视频标明 `kind: "new" | "redo"`）、本次新增调用分组 `calls`、带原因的 `skipped`、按币种汇总的 `estimated_cost` 和价格未知的目标数 `unpriced_count`。合计只含已知价格。联合图按脚本段落和模型分组。若有整组跳过或受阻，服务端会重新排列其余待生成镜头，直到可执行清单稳定，再按最终分组估价。工作台在批量提交时只发送已勾选且列入本次 `targets` 的镜号和对应的已确认时长。镜头可单独设置 `image_model` 或 `video_model`（参考生视频仅 `video_model`），留空继承项目设置；估算、准入与执行共用同一字段，提交时重新读取当前输入和模型，无需提供报价。

修改供应商模型 ID 时，服务端先校验新 ID 能否用作镜头引用，再同步全局设置、项目设置和正式脚本。历史修订保留原 ID。改名和图片版本保存都先取得项目锁，再写入运行库。若项目同步或运行库提交失败，改名会回滚。排除故障后可用原 ID 重试。改名标识和供应商模型在运行库中一同提交。若项目日志清理失败，下次访问会核对标识，保留已提交的改名。服务端在下次改名前会先处理遗留日志。删除项目和覆盖导入与改名共用同一把锁，避免把待恢复的日志移入「已删除项目」。

按集补设定图时传入 `episode_id`，只列本集脚本引用的资产。每行附引用镜号 `shots` 和依赖项 `depends_on`。可执行行附 `billing_mode`，有报价时附逐行的 `estimated_cost`。提交时保留集号，`unit_ids` 只传勾选项。服务端重新核对引用、现有图片和任务，缺少依赖时不会自动提交未勾选的任务。

能确认生成图的描述有变化时，`GET asset-sheets/status`（`get_asset_sheet_status`）返回选中版本的快照、当前描述和 `keep_token`。核对后向 `POST asset-sheets/keep` 或 MCP 工具 `keep_asset_sheet`（EDIT）提交该令牌和 `unit_id`。服务端只替换生成依据中的描述，将确认后的摘要写入清单和选中版本的元数据，保留原始生成记录。若版本或描述又有变化，需重新读取并核对。

参考生视频需要调整到模型支持的时长档位时，未确认的镜头列在 `skipped` 中。`request_duration_seconds` 是建议的档位秒数，该镜头的估算金额单独列出，不计入本次合计。创作者确认后，按镜号传入 `confirmed_request_durations`。整批使用同一档位时也可以传 `confirmed_request_duration_seconds`，单镜设置优先。

提交后立即返回 `generation_batch.batch_id` 和逐目标回执 `members[].receipt`。新建（`submitted`）和复用在途任务（`existing`）都附带任务行。同一目标有不同输入的在途任务时，`conflict` 表示本次未提交，`problem.params.task_id` 指向已有任务。任务结束后可以主动重做。

客户端可通过 `GET /api/v1/tasks/active` 获取正在排队或执行的任务。传入可选查询参数 `project_name` 可限定项目，也可使用 `GET /api/v1/projects/{project_name}/tasks/active`。响应包含 `items` 和 `truncated`。可见的活跃任务超过 5000 条时，返回 5000 条且将 `truncated` 设为 `true`。最近任务列表继续按更新时间分页。

`POST /api/v1/tasks/lookup` 接收 `task_ids` 字符串数组和可选的 `project_name`。同一 ID 只处理一次，超过 200 个不同 ID 时返回 HTTP 400。响应中的 `items` 使用单条任务详情的可见范围及本地化规则，`missing_ids` 包含不存在或超出查询范围的 ID。任务行的 `updated_at` 使用带微秒的 UTC ISO 8601 时间，重试下载回到执行中时，时间严格晚于失败行。参见 [ADR 0010](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0010-generation-batch-receipts.md)。

工作台通过 `useStudioAgent` 将故事设定、分集、写稿和参考图风格提炼请求发给项目会话。Agent 工具按修订号提交分集与镜头，工作台收到项目事件后刷新已提交的内容。

项目资产写入与生成入队共用资产准入锁。上传、供应商素材导入、版本恢复或资产身份变更遇到冲突时，API 返回 HTTP 409，错误码为 `asset_resource_busy`。等待占用目标的任务结束后可重试。角色设定图与参考音频分别检查各自的占用。资产合并同时检查被并方和保留方。仅修改文本、重复提交相同字段值、确认声音通知、追加商品原图和 `dry_run` 预览可在生成期间执行。

同批生成的设定图中同时存在忙碌项与空闲项时，忙碌项返回 `asset_resource_busy`，同批空闲项仍可入队。Agent 查询批次时会读到相同的忙碌原因。应用全局资产到项目时，供应商素材关联复制失败会回滚整批应用，产物清单也保留原状。

任务标识用于串联执行结果与费用记录。续跑视频任务时，会依据提交时锁定的调用上下文查询原任务，避免重复提交和二次扣费。参见 [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md)。

### 供应商抽象 {#provider-abstraction}

跨媒体的能力求值与调用通道装配按有向无环分层组织，并由 `pyproject.toml` 中的 `import-linter` 契约持续守护：

| 模块 | 职责 |
| --- | --- |
| `lib/capabilities/` | 纯能力内核（不依赖配置、装配、调用通道、数据库或网络），依据模型条目、调用端点协议硬边界与能力覆盖统一求值，产出不可变的能力快照。 |
| `lib/config/` | 底层配置读取，只承载全局/项目设置、凭证与项目偏好读取，不承载跨内置与自定义供应商的目标选型、能力合成或项目能力投影。 |
| `lib/backends/` 与 `lib/custom_provider/` | 定义文本、图像、视频和音频的调用通道协议、内置与自定义调用端点描述、端点定义独立解码及设置视图。 |
| `lib/video_runtime/` | 解析媒体模型配置和能力，装配供应商通道，支持视频续跑和单模型连通性探测。 |

供应商模型将 API 模型名与调用端点组合起来，并由后端供应商注册表统一维护厂商分组、扁平内置通道、接入方案标签、默认 `billing_mode` 与可用 Agent 线协议路由，同时服务媒体生成与模型测试与 ArcReel Agent。模型条目保存模型自身的事实与价目表，调用端点声明协议硬边界与执行事实，渠道差异由协议允许范围内的能力覆盖表达；视频预检、费用估算与执行共用同一套纯同步视频请求事实求值。参见 [ADR 0015](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0015-request-capabilities.md)、[ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md)、[ADR 0017](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0017-engine-and-session-binding.md)。

调用链路入口与上游文档来源见[供应商 API 索引](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs)，用户侧配置方式见[供应商与模型配置](../guide/providers.md)。

### 取消与中断的来源 {#cancellation-sources}

创作者可以取消排队中的生成任务；客户端断开时在途任务继续执行。服务收到停机信号后，立即关闭新任务领取与重试下载准入，主动结束项目事件流与 Agent 会话流等活跃 SSE 连接（前端随后自动重连并同步状态，远程 MCP 流式连接随同一停机周期退出），再在停机宽限期内并行等待在途生成任务完成与常驻 Agent 会话优雅退出。

在途生成任务可能因超时或进程在宽限期外终止而中断。服务停机时不主动取消超时的在途任务；重启后，仍处于运行中、已记录供应商任务号、执行检查点有效且调用通道支持续查的视频任务会自动继续轮询并取回原结果，其余中断的在途任务则标记为失败，由创作者决定是否重试。恢复实现见 `lib/generation/restart_recovery.py`，线程写入和落账的取消封装见 `lib/infra/async_thread.py`。试生成与 Agent 会话另有各自的取消入口。参见 [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md)。

### 用量和费用 {#usage-and-cost}

只读工具 `get_project_cost` 默认汇总当前项目已结束的生成与 Agent 调用，传 `view="usage"` 可分页查明细。

调用通道和 Harness 按实际请求报告用量。1.0 的用量视图按模型目录中的 API 价格估算费用，订阅内用量不计入金额。查不到价格时仍可生成。参见 [ADR 0016](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0016-usage-and-api-estimates.md)。

## 剪辑、成片与导出 {#video-composition-and-export}

每集可以有多条具名时间线。1.0 的剪辑模型以各自的最新修订为写入基准。首次装配后，每条时间线独立保存片段顺序和占时，素材跟随镜头当前选中的视频版本。预览与导出共用同一份时间安排。参见 [ADR 0007](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0007-independent-timeline-revisions.md)、[ADR 0008](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0008-shared-playback-schedule.md)。

视频和配音在生成或导入时按内容版本记录轨道与时长。重新选用缺少测量结果的版本时，系统会校验原件并重测。清理本地缓存后，已登记的受管远端视频不计入付费补片范围。时间线详情的 `clips` 以秒表示时间，`trim.basis_version` 仅记录剪入时的版本。换版不会改变入出点。片段状态 `video_short` 表示视频过短，`unit_deleted` 表示镜头已删除，`range_unknown` 表示旧片段的区间无法确认。

项目内的 `GET /edit-timelines/{id}/preview-media` 可传 `revision` 指定修订，默认读取最新版。`schedule` 使用整数微秒。按 `clip_id` 区分同一镜头的不同用法，按 `content_version_id` 复用画面。预览、预演、成片与剪映草稿共用 `place_timeline` 排好的画面、定格、转场、旁白、字幕和配乐。预演和成片将各处绝对边界映射到输出帧。

项目内的 `GET /edit-timelines/{id}` 和 `get_timeline(view="detail")` 支持用 `revision` 读取历史快照。编辑时，`POST /edit-timelines/{id}/edit` 和 `edit_timeline` 共用 `base_revision`、`summary`、`operations`。恢复旧版时，`POST /edit-timelines/{id}/restore` 和 `restore_timeline_revision` 同时提交当前稿的 `base_revision` 和目标 `revision`。

`split` 操作的 `source_at` 从源素材开头计秒。分割保留两段的字幕改字，`insert` 独立插入的片段从原句开始。撤销失效的改字时，按 `subtitle_overrides` 里的片段、序号和原句提交 `set_subtitle`，将 `text` 设为 `null`。音乐轨的 `source_duration` 表示素材总秒数，素材缺失时为 `null`。

服务在该时间线的写锁内核对基线。即使改动的是不同片段，基线过期也会整批拒绝。Web 返回 409，`diagnostic` 提供 `revision_conflict`、`latest_revision` 和最新的 `summary`。Web 保留草稿供作者核对，Agent 重读后重新规划。每条时间线保留最近 200 版，另保留迁入的历史、恢复过的来源版本和排队或执行中的渲染任务引用的修订。

时间线下的 `POST storyboards/{kind}?revision=N` 导出图片包（`images`）、分镜表（`pdf`）或预演（`animatic`）。同一路径的 GET 请求按指定修订核对时效，返回文件所属的剪辑修订 `revision` 和文件版本 `version`。下载时按文件版本和所属修订核对并取快照。预演和成片共用 `lib/final_cut/` 的 FFmpeg 管线。五种导出共用本地渲染队列。参见 [ADR 0008](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0008-shared-playback-schedule.md) 与[剪映草稿导出](../guide/jianying-export.md)。

Agent 用 `list_materials` 查询项目、全局素材或只读项目来源，按需用 `inspect_media` 查看图片、视频联系表与可选检测信号。`manage_material` 可采用全局素材或另存新副本。外部 MCP 用相同凭证向 `POST /api/v1/projects/{project_name}/materials/upload-ticket` 上传 multipart 文件字段 `file`，十分钟内调用 `import_material` 兑换一次性 `upload_ticket`。

## 访问控制与信任边界 {#sandbox-and-security}

工作台以用户名与密码登录并取得 JWT。外部 Agent 使用可撤销的 `arc-` 访问令牌，通过 `/mcp` 调用工具。创建时返回完整令牌，服务端保存其哈希。设置页提供指向当前实例 `/agent-installation-guide.md` 的接入指引。参见 [ADR 0027](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0027-agent-host-trust.md)。

内嵌会话提供四档权限。1.0 的权限模型由 ArcReel 声明工具风险。智能放行优先使用 Harness 的原生判断。子会话的权限受父会话限制。参见 [ADR 0001](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0001-project-write-boundary.md)、[ADR 0019](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0019-tool-risk-and-authorization.md)。部署限制见[威胁模型](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md)和[部署与运维](../ops/deployment.md)。

## 扩展入口 {#related-docs}

着手改动前，请先确认当前的[领域用语](https://github.com/ArcReel/ArcReel/blob/main/GLOSSARY.md)与[架构决策](https://github.com/ArcReel/ArcReel/tree/main/docs/adr)。

### 添加供应商 {#extend-provider}

1. 先从[供应商 API 索引](https://github.com/ArcReel/ArcReel/tree/main/docs/api-docs)定位官方协议文档与现有调用入口。
2. 在调用端点或调用通道中实现鉴权、请求构造、结果解析与错误处理；若是异步调用，还需同步验证超时、轮询与续跑语义。
3. 在目录数据仓库中维护官方模型、能力声明与定价信息，发版流程会自动更新随版本分发的模型目录快照。参见 [ADR 0013](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0013-catalog-and-provider-models.md)。
4. 对照 [ADR 0011](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0011-generation-recovery.md) 与 [ADR 0015](https://github.com/ArcReel/ArcReel/blob/main/docs/adr/0015-request-capabilities.md) 验证入口、请求、用量上报与失败路径，并同步更新面向用户的配置指引。

### 添加工作流阶段 {#extend-workflow-stage}

先定义可从项目状态核验的输入、完成条件和产物。确定人工确认、计费准入、失败恢复和版本语义后，在核心库实现规则，由服务层提供用例，再接入工作流 Skill 或界面。沿[创作流程](../guide/workflows.md)验证创作者能看到阶段状态并继续下一步。
