# ArcReel 外部 Agent 接入任务

你正在协助用户将当前 Agent 宿主连接到 ArcReel。请先完成以下步骤再结束任务；后续的项目创作、质检与剪辑流程由安装好的共享 skills 与 MCP 工具说明提供。

## 1. 安装 ArcReel skills

在当前 Agent 的工作目录中运行：

```bash
npx skills add ArcReel/skills
```

确认安装结果包含 `setup-arcreel-skills` 与配套创作技能（`generate-script`、`generate-assets`、`generate-storyboard`、`edit-video`、`manage-project` 及 `adapt-custom-endpoint`，与内嵌 ArcReel Agent 单源共享）。

## 2. 接入 ArcReel

请立即按 `setup-arcreel-skills` 配置同一实例的宿主 MCP 服务与工作区连接；若已有连接符合 skill 的复用条件，直接复用即可。需要新令牌时，引导用户前往 [ArcReel 设置页的「访问令牌」]({{BASE_URL}}/app/settings?section=access-tokens) 创建一个以 `arc-` 开头的访问令牌（完整令牌仅显示一次，由用户提供给所选 Agent）。按宿主与工作区的本地配置惯例持久化这一连接。

MCP 端点：

```text
{{BASE_URL}}/mcp
```

## 3. 验证连接

核对 `tools/list` 中的工具注解和描述。只读、编辑、付费生成和删除覆盖由宿主分别授权。升级时重新核对视频预检与提交、时间线改名与删除的规则，不要把旧工具的许可复制给新工具。

在 `edit_timeline` 中用 `split` 分割片段，`source_at` 从源素材开头计秒。后半段保留字幕改字。用 `insert` 复用同一镜头时，新片段使用原句。

补片时用 `estimate_generation` 核对每个片段的缺口和每个镜头的估算。调用 `submit_generation` 时，传回所读的 `revision` 和已确认的 `unit_ids`。省略镜头列表会按提交时的全部缺片镜头处理。回执的 `skipped` 中，`reason` 为 `no_longer_missing` 表示入队前该镜头已无需补片，不要为它重试。

当 `list_projects` 返回结构化的 `projects` 列表，且宿主 MCP 与工作区配置均指向同一连接时，即表示接入完成（空列表同样有效）。后续推进进度与创作可按 `get_project_context` 与对应阶段技能执行。
