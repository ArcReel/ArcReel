---
status: accepted
---

# 创作委派限一层，评审只读

视觉评审需要大量图片和视频上下文，主会话只需要判断结果。内嵌 Agent 可以把任务交给独立子会话，评审只获得只读创作工具，不挂载第三方服务。主会话负责后续改动，避免一次检查意外变成重新生成。

## Considered Options

各引擎原生委派能力不一，依赖私有钩子无法一致地限制评审。由 ArcReel 托管一层委派即可分担长任务，多层嵌套则会让审批来源和意外调用难以追踪。

## Consequences

[子 Agent 的权限](0139-tool-risk-and-engine-authorization.md)受父会话约束。只读约束限定 ArcReel 提供的能力，不能代替对本机执行程序的信任（[ADR 0003](0003-project-writes-through-arcreel.md)）。创作工具按业务意图组织，管理账号、凭证或彻底删除内容等操作留给创作者。技能提供创作判断，推进工作读同一份[待处理清单](0091-admission-belongs-to-ai-actions-not-pipeline-position.md)。
