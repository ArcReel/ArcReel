---
status: accepted
---

# 项目 Agent profile 以 .agents/skills 与 AGENTS.md 为单一真相源，采用三方同步与跨平台投影

每个项目目录下物化的内置 Agent 技能与创作指令需要同时满足三项约束：跨全部智能体引擎（Claude Code、Codex、Pi、Antigravity 与自定义 ACP）无摩擦共享、随版本升级自动更新未改动的内置文件，并完整保留创作者在项目内的手工定制与主动删除。

## 规则

- **引擎无关的单一真相源**：内置源统一组织在 `agent_runtime_profile/.agents/skills/<skill-name>/SKILL.md` 与按创作类型区分的 `agent_runtime_profile/AGENTS.{drama,narration,ad}.md`。物化到项目目录后，`.agents/skills/` 与根目录 `AGENTS.md` 为唯一真相源，Codex、Antigravity 与 Pi 原生直读。
- **Claude Code 跨平台投影与桥接**：为让 Claude Code 消费同一份真相源而不复制双份文件，物化阶段为每个技能建立指向 `.agents/skills/<skill-name>` 的单技能相对软链（POSIX）或 NTFS 目录联接（Windows，免管理员权限与开发者模式，失败时自动降级复制）至 `.claude/skills/<skill-name>`，并以极薄的 `CLAUDE.md`（`@AGENTS.md`）桥接，避免 Windows 文件软链权限问题。项目归档导出自动排除临时投影软链与桥接产物。
- **极简受管基线三方同步**：同步入口以当前内置源（按项目 `content_mode` 解析）、项目目录现有文件及上次物化记录的基线清单（manifest）三方决议，实现见 [profile_manifest.py](../../lib/agent/profile_manifest.py) 与 [agent_profile.py](../../lib/agent/agent_profile.py)：
  - 项目文件摘要等于基线记录时，上游更新则替换升级，上游移除则删除并转为 `tombstone`。
  - 项目文件摘要偏离基线时视为本地定制，保留不覆盖；即使上游移除该内置文件，仍保留 `active` 记录以识别其源自内置 profile 的定制。
  - 内置源仍在而项目侧删除了受管文件时，基线转为 `tombstone`，后续同步不再补回；项目侧重新放入同名文件则按仅项目文件保留。
  - 此前无基线记录的同名项目文件，仅在内容与内置源完全一致时建立 `active` 记录，否则保留不覆盖。
- **模式切换重建与回收站保底**：当清单缺失、损坏、schema 版本或 `profile_id` 不匹配，或 `content_mode` 变更时，先将待舍弃的定制常规文件移入项目回收站（见 [ADR 0107](0107-deletion-goes-to-trash-restore-only-adds.md)），再写入新投影与清单。1.0.0-rc 存量老项目迁移按旧基线清理未修改的内置 `.claude/` 文件并切至新规范；用户手工定制在 `.claude/skills/<name>` 的技能保持原样不被删除（若需跨 Codex / Pi / ACP 共享，按升级文档手动复制至 `.agents/skills/<name>`）。

本同步边界仅覆盖 `.agents/skills/`、`AGENTS.md` 及其 Claude Code 投影，不管理存放在 `.arcreel/memory/` 的双作用域 LLM Wiki 项目记忆，记忆模型见 [ADR 0137](0137-dual-scope-llm-wiki-agent-memory.md)。
