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

面向创作者的中文文案核心准则。通用写作见[中文技术写作](../../.agents/skills/tech-doc-style-chinese/SKILL.md)，面向 Agent 的指令按 [writing-for-agents](../../.agents/skills/writing-for-agents/SKILL.md) 组织；面向用户的公开文档与界面保持同一口径。

### 以创作者任务与术语表为中心，结论前置且确认按钮直述结果

- 文案聚焦创作者当前能做什么与下一步怎么走，不暴露 `GLOSSARY.md` 标为 `_Internal_` 的实现概念、API 传参语义或 Spec 防御性长文（文件视图、端点编辑、诊断详情等高级排查场景可保留精确技术名词，主操作区仍先给可读说明）。
- 领域用词取 `GLOSSARY.md` 用户侧约定（`_UI_` 优先），不使用 `_Avoid_` 词；同一功能的按钮、菜单与目标页标题一词一义。
- 先说结论与动作，删除铺垫废话和「导演」等装饰性 AI 寒暄；危险或覆盖确认框的主按钮必须直述结果（如「删除」「替换现有脚本」），不用含糊的「确认」「确定」。

### 平等使用「你」，报错先说原因与可行下一步，保留原样字段与占位符

- 默认省略主语，需指明操作者时统一称「你」，仅在省略后语气生硬时用「请」；操作无法完成时先用「无法…」说明原因并给出真实可行的下一步（不提供明知无效的「重试」），错误码、路径与服务端原文收进可展开详情（无已知原因可说时原文即摘要）。
- 按钮、标签、Tooltip 和单句提示不加句号，多句说明与错误消息照常加句号（标点与范围符号的机械规则由 `frontend/src/i18n/locale-wording.test.ts` 四语单测守护）；占位符前的字段名、原始取值与要求原样输入的格式简写（如 `{field}:`、`'{value}'`、`3-15`）保持原样，不机械替换为全角标点。
