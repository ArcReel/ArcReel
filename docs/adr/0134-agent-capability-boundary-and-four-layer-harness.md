---
status: accepted
---

# Agent 能力二元边界、工具聚合停止条件、只读评审子智能体与四层 Harness 分工

ArcReel 的创作 Agent（内嵌 ArcReel Agent 与通过 `/mcp` 接入的外部 Agent）以「委托 Agent 独立完成全流程视频创作」为目标，而不是机械追求与 Web 界面 1:1 对应。为防止能力断层、工具面膨胀、编排中转冗余与内外宿主发现不对称，Agent 能力面与运行时 Harness 按以下四项架构边界组织。

## 1. Agent 能力覆盖的二元边界与承诺口径

- **纳入 Agent 工具集的项目创作闭环**：项目创作配置（`patch_project` 与 Web 共享校验）、集生命周期与空白脚本（`manage_episode`）、源文与脚本规划/编写/编辑、全项目资产图状态查询（`get_asset_sheet_status`，明确区分于制作计划的「仅目标集引用资产」）、资产与角色衍生管理（列举、级联重命名、合并、回收站删除）、全目标提示词预览（`get_prompt_preview` 覆盖分镜/视频单元、四类资产与角色衍生）、全媒体版本查看与恢复（`list_resource_versions` / `restore_resource_version` 覆盖 9 类资源）、分镜尾帧、多宫格能力/列表与单张联合图重绘、音频能力/音色发现与两步角色声音样例（生成候选与确认采用严格分离）、本地全局资产库复用（`list_global_assets` / `apply_global_assets` / `save_asset_to_global_library`，仅限本地跨项目复用，严守 [ADR 0114](0114-agent-asset-library-upload-needs-explicit-request.md) 不触发供应商素材库上传）、剪辑时间线全生命周期与成片/剪映草稿导出、项目活跃任务查询/单任务取消/续取失败下载（`retry_task_download` 严格仅原地接续取件，绝不新建付费生成，且与 `cancel_task` 一同校验任务归属目标项目）与项目费用估算/使用记录查询。
- **不纳入 Agent 工具集、归属 Web 与系统管理面的五类能力**：
  1. 浏览器二进制媒体上传（资产原图、本地尾帧、风格参考图、BGM 等）；
  2. 纯感官或强视觉交互操作（音频试听播放、交互式整本源文 `episode-replan` 范围比对采纳）；
  3. 不可逆彻底删除（清空回收站、彻底删除删除记录或已删除项目，见 [ADR 0107](0107-deletion-goes-to-trash-restore-only-adds.md)）；
  4. 项目归档导入与导出；
  5. 实例/账号级系统管理（供应商与密钥、对象存储连接、供应商素材库账号绑定、市场源与全局系统设置；低频自定义调用端点适配继续沿用 [ADR 0069](0069-embedded-agent-http-api-access.md) 与 `adapt-custom-endpoint`）。
- **承诺口径**：在维持 [ADR 0069](0069-embedded-agent-http-api-access.md)（内嵌短期管理员 JWT）与 [ADR 0065](0065-remote-mcp-trusts-existing-api-keys.md)（远程受信任 `arc-` API Key）既有 HTTP 鉴权模型的前提下，「不纳入」的承诺是这些能力不进入创作工具集、且内置创作流程不再依赖原始 HTTP 旁路，而非收紧既有的 HTTP 层权限边界。未来迭代的新增或修改项目创作能力，在实现与审查阶段按 `docs/standards/general.md` 同步评估 Agent 覆盖，不引入 Web-Agent 1:1 机械静态或 CI 强门禁。

## 2. 工具聚合的 4 条停止条件

工具面沿用 [ADR 0087](0087-agent-toolset-single-declaration.md) 双宿主单源声明，按领域语义整合高重叠微工具、删除工具描述中的重复流程散文并强化自解释结构化错误，不设僵硬工具数量 KPI，不保留旧工具名兼容别名层。聚合操作受四条硬停止条件约束：

1. **不跨迁移阻断策略合并**：`Blocked`、`Exempt`、`ReadCheck` 三类迁移策略的工具不得合入同一工具，确保 [ADR 0062](0062-artifact-lifecycle-and-currency.md) 入口声明级阻断与修复通道边界清晰。
2. **不混用长任务与非长任务语义**：`long_task=True`（内嵌同步等待终态、远程返回 `generation_batch` 轮询）与非长任务工具不得揉入同一工具。
3. **不跨项目作用域合并**：无目标项目的 `UnscopedToolDeclaration`（如 `list_projects`、`create_project`、`list_global_assets`）与项目内 `ToolDeclaration` 不得合入同一工具。
4. **不将只读评审隔离工具与写工具合并**：受 `AgentAccessPolicy.READ_ONLY_SUBAGENT_TOOLS` 保护的读工具（`inspect_images`、`inspect_video_units`）必须与全部写工具及控制工具保持独立声明。

## 3. 仅保留 2 个只读视觉评审子智能体的依据

- 编排型专用子智能体无独立权限边界也无独立模型路由，仅对服务端工具做薄壳封装且硬编码进工作流 `preprocessor` 字段，增加延迟与上下文损耗。全部 5 个编排型子智能体（3 个脚本规划壳、`create-episode-script`、`generate-assets`）已撤除，`WorkflowRule` 与 `get_workflow_plan` 移除 `preprocessor` 耦合，使 `prepare_script_plan` 输出宿主无关的 `episode_id`、`script_plan_kind` 与 `required_artifact`。
- 仅保留 `review-images` 与 `review-footage` 两个极薄只读角色声明，依据有二：一是 `AgentAccessPolicy.READ_ONLY_SUBAGENT_TOOLS` 按子智能体名称在运行时实施代码级只读工具白名单，物理杜绝审阅期误触发写入或付费生成；二是将大体积 base64 图片与视频联系表隔离在子上下文内，只向主会话返回纯文字报告。
- 主 Agent 上下文管理明确分工：短小工具编排由主 Agent 直接执行；长源文细读、跨集梳理或大批量可独立验收的准备工作由主 Agent 主动派发通用子智能体（只传目标 ID、文件路径与交付要求，收回精简摘要）；批量审图与审片派发上述两个只读视觉评审子智能体。

## 4. 四层 Harness 分工与内外单源共享

| 层 | 事实源 | 职责边界 |
| --- | --- | --- |
| **Layer 1：Agent 工具集（MCP）** | `server/agent_toolset/` | 能力边界、强类型参数校验、与 Web 共享的事务锁/revision 守卫及自解释结构化错误，不夹带长篇流程教程。 |
| **Layer 2：制作计划** | `get_workflow_plan`（`lib/workflow/`） | 权威项目状态、操作准入（`status.operations`）与宿主无关的结构化 `next_action` / `next_alternatives`。 |
| **Layer 3：Skills（渐进披露 + 内外单源共享）** | `agent_runtime_profile/.claude/skills/` | 创作方法、跨工具编排配方与视觉审阅 rubric（`generate-assets/references/image-review.md`、`edit-video/references/footage-review.md`）；合并剧情/旁白/广告工作流副本为统一 `video-workflow/SKILL.md` 及按需参考文档，参照 `adapt-custom-endpoint` 由 `.github/workflows/sync-public-skills.yml` 单源镜像至公开仓库 `ArcReel/skills`，与外部专用接入技能 `skills/setup-arcreel-skills/` 共同服务外部 MCP 宿主。 |
| **Layer 4：内嵌宿主壳** | `agent_runtime_profile/CLAUDE.*.md` | 极薄运行环境约束：模式身份、项目根 cwd 与隐式项目约定、路径/沙箱/记忆规则、主 Agent 上下文管理与只读视觉评审派发时机。 |

## Considered Options

- **继续在 `skills/` 与 `agent_runtime_profile/` 分别维护外部分发技能与内嵌技能**：否决。两处长期漂移导致外部 Agent 缺少质检、剪辑、多宫格与版本回滚等核心创作指引；将全部共享技能与审阅 rubric 统一维护在 `agent_runtime_profile/.claude/skills/` 并采用可移植相对链接单源镜像，可同时消除重复与能力断层。
- **保留 Web-Agent 1:1 自动化强门禁或为旧工具名保留兼容别名层**：否决。机械 1:1 门禁会把浏览器上传、音频播放等非 Agent 场景强行塞进工具面或制造大量豁免噪音；保留旧工具名别名层会加倍膨胀 MCP 工具上下文开销并制造双契约漂移。
- **用纯提示词约束审图/审片只读、撤除全部子智能体**：否决。提示词无法提供运行时硬隔离，也无法将几十张高分辨率图片与视频联系表从主会话上下文窗口中隔离出去。

## Consequences

- 老项目升级时仍严格遵循 [ADR 0128](0128-project-agent-profile-three-way-sync.md) 的三方同步语义：未修改的已退役子智能体与旧参考文件自动清理并转 `tombstone`，用户定制过的旧文件完整保留且在设置页继续识别为本地定制。
- 镜像到 `ArcReel/skills` 的共享技能严禁出现内嵌专属 `.claude/` 路径，所有跨文件引用使用可移植相对路径，由 `tests/unit/test_distributed_skills.py` 与 `scripts/lint_agent_runtime_profile.py` 机械守护。
- `adapt-custom-endpoint` 仍经 [ADR 0069](0069-embedded-agent-http-api-access.md) 与 `.arcreel/settings.json` 服务低频自定义端点适配；其余项目创作主链路全部收归双宿主正式 MCP 工具。
