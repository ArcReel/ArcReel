# 内置技能维护

## skill-creator

[skill-creator](../.agents/skills/skill-creator/SKILL.md) 面向任意任务。它从真实请求提取可复用的操作和验收条件，不预设行业流程。

同步上游时，按以下范围核对。

- [Agent Skills 规范](https://agentskills.io/specification)定义技能包结构、YAML 元数据和渐进加载方式。为兼容该规范和 ArcReel 市场预检，`name` 须与目录名相同，最长 64 个字符，完整匹配 `[a-z0-9]+(-[a-z0-9]+)*`。
- [Anthropic 的 skill-creator](https://github.com/anthropics/skills/tree/b9e19e6f4477/skills/skill-creator) 提供提取意图、根据纠正意见改写和验证触发边界的方法。包内不附带依赖 `claude` CLI 的评测脚本。
- [OpenAI 的 skill-creator](https://github.com/openai/skills/tree/4ab6e0fd99c6/skills/.system/skill-creator) 说明如何控制上下文用量、按任务风险选择指令精度和拆分资源。包内不生成特定宿主的 `agents/openai.yaml`。
