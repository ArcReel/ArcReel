---
paths:
  - "frontend/src/i18n/zh/**"
  - "lib/i18n/zh/**"
  - "website/docs/**"
  - "README.md"
  - "CONTRIBUTING.md"
  - "docs/**"
  - "AGENTS.md"
  - "GLOSSARY.md"
  - "**/CLAUDE.md"
  - ".claude/rules/**"
  - ".agents/skills/**/*.md"
  - "agent_runtime_profile/**/*.md"
---

# 中文文案

通用中文技术写作见 [tech-doc-style-chinese](../../.agents/skills/tech-doc-style-chinese/SKILL.md)，Agent 文档见 [writing-for-agents](../../.agents/skills/writing-for-agents/SKILL.md)；标点与范围符号由 `frontend/src/i18n/locale-wording.test.ts` 守护。

### 术语遵从 GLOSSARY，破坏性操作直述结果，报错折叠原始详情

- **术语纪律**：面向创作者的界面与公开文档优先采用 `GLOSSARY.md` 的 `_UI_` 词，不暴露 `_Internal_` 概念或使用 `_Avoid_` 词（文件视图、端点编辑与诊断详情等高级排查场景可保留精确技术名词，主操作区仍先给可读说明）。
- **破坏性确认按钮**：删除、覆盖等破坏性确认框主按钮直述结果（如「删除」「替换现有脚本」），不用含糊的「确认」「确定」。
- **可执行报错**：报错先说明原因与真实可行的下一步（不提供明知无效的「重试」），错误码、路径与服务端原文收进可展开详情（无已知原因时原文即摘要）。
