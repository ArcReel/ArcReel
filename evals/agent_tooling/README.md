# ArcReel 智能体与内部工具评测套件

本目录存放从真实使用失败案例中提炼的可编辑评测用例，统一由 [`scripts/run_agent_evals.py`](../../scripts/run_agent_evals.py) 在独立临时工作目录中加载仓库当前真实的 `AGENTS.md`、技能（`.agents/skills/` 与 `agent_runtime_profile/.agents/skills/`）、系统提示词（`build_append_system_prompt`）、MCP 工具声明（`server/mcp/session_mcp.py`）和内部脚本（`scripts/gate.py`、`scripts/local_instance.py`、`website/scripts/check-consistency.mjs`）运行。

## 运行方式

```bash
# 1. 仅跑确定性结构与工具契约检查（不调用模型，约 1-2 秒）
uv run python scripts/run_agent_evals.py --checks-only

# 2. 跑完整评测（含结构检查 + 11 条真实智能体并行评测）
uv run python scripts/run_agent_evals.py --live --concurrency 4

# 3. 只跑单个轨道或单个用例，迭代修改提示词/技能/工具后快速复测
uv run python scripts/run_agent_evals.py --live --suite embedded_agent --concurrency 4
uv run python scripts/run_agent_evals.py --live --case repo_translation_lock --trials 3

# 4. 导出详细结果（含每条用例的命令、MCP 调用轨迹与失败断言）
uv run python scripts/run_agent_evals.py --live --concurrency 4 --out /tmp/eval-report.json
```

## 编辑与扩展

- 修改或新增评测用例：直接编辑 [`cases.json`](cases.json)。提示词保持真实用户口吻，不出现 `eval`、`test`、`benchmark` 等元词，避免泄露评测意图。
- 修改被测对象：直接编辑仓库里的 `AGENTS.md`、`agent_runtime_profile/`、`.agents/skills/`、`server/agent_toolset/`、`server/mcp/session_mcp.py`、`server/agent_runtime/`、`scripts/` 或 `website/scripts/`，再次运行 `run_agent_evals.py` 即可看到分数变化。
- 每个用例都在独立的临时工作目录与独立回环 MCP 实例上运行，避免修改开发者的真实 `projects/` 或主仓库工作区；注意本地 runner 以完全访问模式调用 Codex CLI（非操作系统级沙箱隔离），仅建议在受信任的开发环境中执行。
