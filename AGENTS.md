# ArcReel

AI 视频创作平台，将小说、剧本或创作构想转化为短视频。三层结构：`frontend/`（React SPA）→ `server/`（FastAPI）→ `lib/`（核心库）。内嵌创作 Agent 的配置源在 `agent_runtime_profile/`。独立的 uv workspace 子包位于 `packages/`，分别维护市场源与端点定义、模型目录的数据格式与校验器。

## 工具链与校验

后端使用 `uv`，前端与文档站使用 `pnpm`。修改代码或测试时，先按 `docs/agents/testing.md` 选择并运行相关测试；push 前需运行完整闸门（在团队流程中由负责 push 的角色执行）：

```bash
uv run python scripts/gate.py --changed            # 开发快检（默认相对 origin/main）
uv run python scripts/gate.py --changed --full     # push 前完整运行受影响域
uv run python scripts/gate.py backend frontend     # 或直接点名域；各域的触发路径与步骤见 --list
```

全量后端与前端测试跨 worktree 排队，静态检查与定向测试可并行。相关测试必须实际运行并通过。新增或升级依赖见 `docs/agents/dependencies.md`。开发服务器、数据库迁移、分支与提交规范见 `CONTRIBUTING.md`。

## Code Review Rules

审查 diff 时，按 `CODING_STANDARDS.md` 的索引读取改动路径命中的规范，引用「文件 + 规则标题」报告违规。

## 架构

架构总览、扩展新供应商、扩展新工作流阶段：`website/docs/dev/architecture.md`。

## 文档维护

修改可观察行为或项目约定时，同一变更更新相关文档和对应译文。调整领域术语、架构决策、公开文档或文档结构前，读 [文档维护](docs/agents/domain.md)。

## Agent skills

- 三处 `skills/` 目录职责：`.agents/skills/` 存放本仓研发与工程协作技能，`agent_runtime_profile/.agents/skills/` 存放内嵌 ArcReel 创作 Agent 的运行时共享技能，`skills/` 存放面向外部宿主发布的 `setup-arcreel-skills` 与开源许可（与前者合并同步至 `ArcReel/skills`）。
- 找用户与审查裁决：是否找用户按 `escalation` skill，审查发现裁决按 `review-adjudication` skill。
- 测试与纠偏：新增或修改测试按 `test-audit` 与 `tdd` 守住契约门禁；按需用 `no-comments` 清理冗余注释、用 `correct` / `reflect` 将重复错误固化进结构与技能（`reflect` 仅修改本仓自有文档/技能与 `Pollo3470/skills`，不手改 `skills-lock.json` 跟踪的上游第三方 skill；AFK 编排路由走 `model-routing`）。
- 议题追踪：GitHub Issues，用 `gh` CLI 操作；Spec 与 ticket 的约定见 `docs/agents/issue-tracker.md`。
- Triage 标签状态机：`docs/agents/triage-labels.md`。
- 项目 schema 迁移：新增或修改 `lib/project/project_migrations/` 的迁移步、改动产物补录规划器时读 `docs/agents/project-migrations.md`。
