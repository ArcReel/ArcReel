---
status: accepted
---

# Agent 能力二元边界、单层托管编排与四层 Harness 分工

ArcReel 的创作 Agent（内嵌 ArcReel Agent 与通过 `/mcp` 接入的外部 Agent）以「委托 Agent 独立完成全流程视频创作」为目标，而不是机械追求与 Web 界面 1:1 对应。1.0.0-rc 在多引擎运行时上将能力面、跨引擎单层托管编排与四层 Harness 统一收口为以下边界。

## 1. Agent 能力覆盖的二元边界与承诺口径

- **纳入 Agent 工具集的项目创作闭环**：项目创作配置（`patch_project` 与 Web 共享校验）、集生命周期与空白脚本（`manage_episode`）、源文与脚本规划/编写/编辑、全项目资产图状态查询（`get_asset_sheet_status`）、资产与角色衍生管理（列举、级联重命名、合并、回收站删除）、全目标提示词预览（`get_prompt_preview`）、全媒体版本查看与恢复（`list_resource_versions` / `restore_resource_version`）、分镜尾帧、多宫格能力/列表与单张联合图重绘、音频能力/音色发现与两步角色声音样例、本地全局资产库复用（严守 [ADR 0114](0114-agent-asset-library-upload-needs-explicit-request.md) 不触发供应商素材库上传）、双作用域 LLM Wiki 记忆的 10 个读写检索工具（见 [ADR 0137](0137-dual-scope-llm-wiki-agent-memory.md)）、剪辑时间线全生命周期与成片/剪映草稿导出、项目活跃任务查询/单任务取消/续取失败下载（`retry_task_download` 严格仅原地接续取件，绝不新建付费生成）与项目费用估算/使用记录查询。
- **不纳入 Agent 工具集、归属 Web 与系统管理面的五类能力**：
  1. 浏览器二进制媒体上传（资产原图、本地尾帧、风格参考图、BGM 等）；
  2. 纯感官或强视觉交互操作（音频试听播放、交互式整本源文 `episode-replan` 范围比对采纳）；
  3. 不可逆彻底删除（清空回收站、彻底删除删除记录或已删除项目，见 [ADR 0107](0107-deletion-goes-to-trash-restore-only-adds.md)）；
  4. 项目归档导入与导出；
  5. 实例/账号级系统管理（媒体供应商与密钥、智能体接入与 CLI 管理、第三方 MCP 服务注册表、对象存储连接、供应商素材库账号绑定、市场源与全局系统设置；低频自定义调用端点适配继续沿用 [ADR 0069](0069-embedded-agent-http-api-access.md) 与 `adapt-custom-endpoint`）。
- **承诺口径**：在维持 [ADR 0069](0069-embedded-agent-http-api-access.md) 与 [ADR 0065](0065-remote-mcp-trusts-existing-api-keys.md) 既有鉴权模型的前提下，「不纳入」的承诺是这些能力不进入创作工具集、且内置创作流程不再依赖原始 HTTP 旁路，而非引入 Web-Agent 1:1 机械 CI 门禁。

## 2. 工具聚合的 4 条停止条件

工具面沿用 [ADR 0087](0087-agent-toolset-single-declaration.md) 双宿主单源声明，按领域语义整合高重叠微工具并强化自解释结构化错误，受四条硬停止条件约束：

1. **不跨迁移阻断策略合并**：`Blocked`、`Exempt`、`ReadCheck` 三类迁移策略的工具不得合入同一工具，确保 [ADR 0062](0062-artifact-lifecycle-and-currency.md) 入口声明级阻断清晰。
2. **不混用长任务与非长任务语义**：`long_task=True`（双宿主统一异步提交并返回 `generation_batch` 句柄）与非长任务工具不得揉入同一工具。
3. **不跨项目作用域合并**：无目标项目的 `UnscopedToolDeclaration`（如 `list_projects`、`create_project`、`list_global_assets`、5 个用户记忆工具）与项目内 `ToolDeclaration` 不得合入同一工具。
4. **不将只读评审工具与写工具合并**：视觉评审只读工具（`inspect_images`、`inspect_video_units`）及只读查询工具必须与写工具、付费生成工具保持独立声明，确保服务端只读 MCP 令牌可精确裁剪。

## 3. 跨引擎单层托管编排 `delegate_task` 与只读视觉评审

1.0.0-rc 移除了原绑定 Claude SDK 的子智能体名称硬白名单（`AgentAccessPolicy.READ_ONLY_SUBAGENT_TOOLS`），改为在内嵌会话级回环 MCP 中提供引擎无关的单层托管编排工具 `delegate_task`（[delegation.py](../../server/agent_runtime/delegation.py)），支持 `mode="async"`（复用持久化 `wakeup_delivery` 唤醒）与短任务 `mode="wait"`，并复用既有前端子时间线卡片展示：

- **单层防嵌套**：子会话 MCP 令牌中明确不暴露 `delegate_task`，杜绝多层嵌套子智能体树。
- **`role="review"`（跨引擎只读视觉评审）**：
  - 服务端为该子会话签发的回环 MCP 令牌物理仅挂载只读工具子集（`inspect_images`、`inspect_video_units` 与只读查询工具），且不挂载任何第三方 MCP 服务，在经由该只读 MCP 令牌发起的全部调用上物理杜绝误写项目数据或误触发付费生成；
  - 将大体积高清图片与视频联系表隔离在子上下文内，支持指定视觉能力更强的智能体接入/模型，只向主会话返回精简文字评审报告；
  - 对已知内置引擎驱动同时收紧其内置工具权限为只读约束；对外部不透明的自定义本地 ACP 智能体，服务端无法剥夺其自身宿主文件或命令能力，该残余边界见 [ADR 0003](0003-agent-project-json-edits-via-tools.md)。
- **`role="general"`（通用子会话）**：用于长源文梳理、多集并行准备等可独立验收任务并返回精简摘要。
- **主会话直调安全阀**：`inspect_images` 与 `inspect_video_units` 在工具层收紧单次默认载荷上限并支持分页拉取，防止主会话直接调用时爆上下文。

## 4. 四层 Harness 分工与内外单源共享

| 层 | 事实源 | 职责边界 |
| --- | --- | --- |
| **Layer 1：Agent 工具集（MCP）** | `server/agent_toolset/` | 能力边界、强类型参数校验、与 Web 共享的事务锁/revision 守卫、统一异步批次契约与自解释结构化错误，不夹带长篇流程教程。 |
| **Layer 2：制作计划** | `get_workflow_plan`（`lib/workflow/`） | 权威项目状态、操作准入（`status.operations`）与宿主无关的结构化 `next_action` / `next_alternatives`。 |
| **Layer 3：Skills（渐进披露 + 内外单源共享）** | `agent_runtime_profile/.agents/skills/` | 创作方法、跨工具编排配方、LLM Wiki 维护规程与视觉审阅 rubric（`generate-assets/references/image-review.md`、`edit-video/references/footage-review.md`）；由 `.github/workflows/sync-public-skills.yml` 单源镜像至公开仓库 `ArcReel/skills`，与 `skills/setup-arcreel-skills/` 共同服务外部 MCP 宿主。 |
| **Layer 4：内嵌宿主壳** | `agent_runtime_profile/AGENTS.{drama,narration,ad}.md` | 极薄运行环境约束：模式身份、项目根 cwd 与隐式项目约定、记忆维护规程、主 Agent 上下文管理与 `delegate_task(role="review")` 派发时机；对 Claude Code 通过 `CLAUDE.md`（`@AGENTS.md`）与单技能软链/目录联接投影（见 [ADR 0128](0128-project-agent-profile-three-way-sync.md)）。 |

## Considered Options

- **继续依赖各引擎原生子智能体与 Claude 专属 `PreToolUse` 白名单**：否决。Pi 与多数 ACP 智能体没有原生子智能体机制，且引擎私有钩子无法跨引擎复用；由 ArcReel 服务端在回环 MCP 令牌层托管 `delegate_task` 可使全部引擎获得齐平的只读视觉评审与上下文隔离能力。
- **开放多级嵌套子智能体树或 Git worktree 隔离**：否决。视频创作编排单层托管即可满足并行准备与视觉评审需求，多层嵌套会显著增加状态复杂度与意外花费风险。

## Consequences

- 镜像到 `ArcReel/skills` 的共享技能严禁出现内嵌专属 `.claude/` 路径，所有跨文件引用使用可移植相对路径，外部分发目录的路径禁令与链接可达性由 `tests/unit/test_distributed_skills.py` 守护；`scripts/lint_agent_runtime_profile.py` 另行校验内嵌 profile 按创作类型物化后的 Markdown 指针可达性。
- `adapt-custom-endpoint` 仍经 [ADR 0069](0069-embedded-agent-http-api-access.md) 与 `.arcreel/settings.json` 服务低频自定义端点适配；其余项目创作主链路全部收归双宿主正式 MCP 工具。
