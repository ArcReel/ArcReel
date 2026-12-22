# 内置技能维护

## skill-creator

[skill-creator](../.agents/skills/skill-creator/SKILL.md) 面向任意任务。它从真实请求提取可复用的操作和验收条件，不预设行业流程。

同步上游时，按以下范围核对。

- [Agent Skills 规范](https://agentskills.io/specification)定义技能包结构、YAML 元数据和渐进加载方式。名称校验与可选展示字段沿用 ArcReel 的约定。
- [Anthropic 的 skill-creator](https://github.com/anthropics/skills/tree/main/skills/skill-creator) 提供提取意图、根据纠正意见改写和验证触发边界的方法。包内不附带依赖 `claude` CLI 的评测脚本。
- [OpenAI 的 skill-creator](https://github.com/openai/skills/tree/main/skills/.system/skill-creator) 说明如何控制上下文用量、按任务风险选择指令精度和拆分资源。包内不生成特定宿主的 `agents/openai.yaml`。
