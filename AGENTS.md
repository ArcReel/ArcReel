# ArcReel

开源自托管、Agent 驱动的 AI 视频创作工作台：创作者经 Web 工作台、内嵌多引擎 Agent 或外部 `/mcp` 协作，完成从源文件到成片或剪映草稿的可审核生产流水线。

三层结构为 `frontend/`（React SPA）→ `server/`（FastAPI、应用服务、Agent 运行时与 MCP）→ `lib/`（领域核心与基础设施）；项目数据落在项目目录，业务库同时兼容 SQLite 与 PostgreSQL。内嵌创作 Agent 配置源在 `agent_runtime_profile/`；市场源与模型目录的独立 uv workspace 子包在 `packages/`。

## 工具链与校验

后端使用 `uv`，前端与文档站使用 `pnpm`。改动代码或测试时，按 `docs/agents/testing.md` 选跑相关测试；push 前运行受影响域完整闸门：

```bash
uv run python scripts/gate.py --changed            # 开发快检（默认相对 origin/main）
uv run python scripts/gate.py --changed --full     # push 前完整运行受影响域
uv run python scripts/gate.py backend frontend     # 或直接点名域；各域规则见 --list
```

新增或升级依赖见 `docs/agents/dependencies.md`；开发服务器、数据库迁移、分支与提交规范见 `CONTRIBUTING.md`。

## Code Review Rules

审查 diff 时，按 `CODING_STANDARDS.md` 的索引读取改动路径命中的规范，引用「文件 + 规则标题」报告违规。

## 文档与约定

- **产品与术语**：产品边界与设计原则见 `PRODUCT.md`；领域与界面规范用词见 `GLOSSARY.md`。
- **架构**：模块边界、扩展供应商与工作流阶段见 `website/docs/dev/architecture.md`。
- **文档维护**：改动可观察行为或项目约定时同步更新相关文档及译文；调整领域术语、ADR、公开文档或文档结构前读 `docs/agents/domain.md`。
- **议题与分诊**：GitHub Issues，Spec/ticket 约定见 `docs/agents/issue-tracker.md`，标签状态机见 `docs/agents/triage-labels.md`。
