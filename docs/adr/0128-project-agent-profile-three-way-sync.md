---
status: accepted
---

# 项目 Agent profile 以 .agents/skills 与 AGENTS.md 为单一真相源，采用三方同步与跨平台投影

每个项目目录下物化的内置 Agent 技能与创作指令需要同时满足三项约束：跨全部智能体引擎（Claude Code、Codex、Pi、Antigravity 与自定义 ACP）无摩擦共享、随版本升级自动更新未改动的内置文件，并完整保留创作者在项目内的手工定制与主动删除。

## 规则

- **引擎无关的单一真相源**：内置源统一组织在 `agent_runtime_profile/.agents/skills/<skill-name>/SKILL.md` 与按创作类型区分的 `agent_runtime_profile/AGENTS.{drama,narration,ad}.md`。物化到项目目录后，`.agents/skills/` 与根目录 `AGENTS.md` 为唯一真相源，Codex、Antigravity 与 Pi 原生直读。
- **Claude Code 跨平台投影与桥接**：为让 Claude Code 消费同一份真相源而不复制双份文件，物化阶段为每个技能建立指向 `.agents/skills/<skill-name>` 的单技能相对软链（POSIX）或 NTFS 目录联接（Windows，免管理员权限与开发者模式，失败时自动降级复制）至 `.claude/skills/<skill-name>`，并在项目根目录尚无 `CLAUDE.md` 时生成极薄的 `CLAUDE.md`（`@AGENTS.md`）桥接，避免 Windows 文件软链权限问题。在增量迁移与常规投影下，若旧项目已有手工定制的 `CLAUDE.md`，同步会保留原文件而不会覆写为 `@AGENTS.md` 桥接（此时 Claude Code 不会自动读取 `AGENTS.md`，如需统一请将定制合并入 `AGENTS.md` 后移除旧 `CLAUDE.md` 并重启服务重建桥接；但触发下文「模式切换重建与回收站保底」的全量重建时，定制 `CLAUDE.md` 会移入项目回收站并写入 `@AGENTS.md` 桥接）。项目 ZIP 归档导出会排除整个 `.agents/`、`AGENTS.md`、`.claude/` 与 `CLAUDE.md`（含用户定制），导入时会按当前内置 profile 重新物化；仅通过项目 ZIP 迁移时需单独备份定制技能与指令文件。
- **极简受管基线三方同步**：同步入口以当前内置源（按项目 `content_mode` 解析）、项目目录现有文件及上次物化记录的基线清单（manifest）三方决议，实现见 [profile_manifest.py](../../lib/agent/profile_manifest.py) 与 [agent_profile.py](../../lib/agent/agent_profile.py)：
  - 项目文件摘要等于基线记录时，上游更新则替换升级，上游移除则删除并转为 `tombstone`。
  - 项目文件摘要偏离基线时视为本地定制，保留不覆盖；即使上游移除该内置文件，仍保留 `active` 记录以识别其源自内置 profile 的定制。
  - 内置源仍在而项目侧删除了受管文件时，基线转为 `tombstone`，后续同步不再补回；项目侧重新放入同名文件则按仅项目文件保留。
  - 此前无基线记录的同名项目文件，仅在内容与内置源完全一致时建立 `active` 记录，否则保留不覆盖。
- **模式切换重建与回收站保底**：1.0.0-rc 存量老项目若持有 `schema_version = 1` 且 `profile_id` 匹配、字段合法的旧清单，同步会原地迁移至 v2 清单并直接采用请求 `content_mode`（不触发全量重建），按旧基线清理未修改的内置 `.claude/` 文件并切至新规范，此时用户手工定制在 `.claude/skills/<name>` 的技能保持原样留在原路径（若需跨 Codex / Pi / ACP 共享，按升级文档手动复制至 `.agents/skills/<name>`）。全量重建（`_full_reset_from_profile`）仅在清单缺失或损坏、`schema_version` 既非 1 也非 2、`profile_id` 不匹配、`content_mode` 非法，或 v2 清单的 `content_mode` 与请求值不同时触发：同步会先将 `.agents/`、`AGENTS.md`、`.claude/` 及根目录 `CLAUDE.md` 中待舍弃的定制常规文件移入项目回收站（见 [ADR 0107](0107-deletion-goes-to-trash-restore-only-adds.md)），再删除旧目录与旧 `CLAUDE.md`，并从空清单重新物化当前内置 profile 与 `@AGENTS.md` 桥接（旧清单中的 `tombstone` 会随空清单清除，此前被项目侧删除的内置技能会重新物化为 `active`）。因回收站恢复遵循「只新增、不覆盖」，当恢复的原定制技能与新 profile 同名冲突时，回收站会以历史版本或自动换名形式落盘，需比对内容后手动合并回 `.agents/skills/<name>`；原定制 `CLAUDE.md` 同样可从项目回收站恢复后将其指令合并入 `AGENTS.md`。

本同步边界仅覆盖 `.agents/skills/`、`AGENTS.md` 及其 Claude Code 投影，不管理双作用域 LLM Wiki 记忆——项目记忆存放在项目目录下的 `.arcreel/memory/`，用户记忆存放在数据根下的 `users/<user_id>/memory/`，记忆模型见 [ADR 0137](0137-dual-scope-llm-wiki-agent-memory.md)。
