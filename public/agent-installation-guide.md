# ArcReel 外部 Agent 接入

在当前工作区连接同一台 ArcReel 实例，验证访问后报告结果。接入本身无需建项目或提交生成任务。

## 1. 安装技能

在宿主工作目录运行 `npx skills add ArcReel/skills`。选用外部接入技能 `setup-arcreel-skills` 和五个与工作台共用的技能。

| 任务 | 技能 |
| --- | --- |
| 构思、改编、分集与写稿 | `generate-script` |
| 登记资产、制作与审阅设定图 | `generate-assets` |
| 分镜图、宫格、视频与中断恢复 | `generate-storyboard` |
| 审片、剪辑、配音与导出 | `edit-video` |
| 适配自定义调用端点 | `adapt-custom-endpoint` |

## 2. 配置与验证

按 `setup-arcreel-skills` 配置宿主的 `arcreel` 服务和工作区连接。端点为 `{{BASE_URL}}/mcp`。配置一致时直接复用。缺少令牌时，请用户在[访问令牌]({{BASE_URL}}/app/settings?section=access-tokens)创建 `arc-` 开头的令牌。完整值只显示一次。通过宿主的安全输入方式收取，作为 Bearer 凭证使用，不在回复中回显或提交到版本库。

重新加载配置，核对 `tools/list` 中的注解和描述。外部宿主自行授权只读、编辑、付费生成和删除覆盖操作。升级后重新检查规则，尤其要分开授权预检与提交。无参数调用 `list_projects`，返回结构化 `projects` 列表且两处连接一致即完成接入，空列表也有效。

## 3. 收到创作委托后

- 从 `list_projects` 选择项目，或按委托用 `create_project` 建项。项目级工具显式传 `project`。用 `get_project_context` 定位分集、资产和待处理清单。外部宿主用 `list_project_files`、`read_project_file` 查业务文本，用 `inspect_media` 看媒体。
- 用 `get_episode_source` 和 `get_episode_script` 读取原文与脚本，修改时带回各自的修订号。用 `upsert_project_assets` 登记资产，`patch_episode_script` 分批追加或局部改稿。
- `estimate_generation` 只预检，`submit_generation` 才提交付费任务。时间线补片限定在所读 `revision` 和选定的 `unit_ids`。保存 `batch_id`，按 `poll_after_seconds` 调 `get_generation_status` 到 `done=true`。逐项看 `problem.action`，下载失败用 `retry_task_download` 接续取件，切勿重发整批。
- 用 `get_timeline` 查剪法，`create_timeline` 创建或复制，`edit_timeline` 按修订号修改，`export_timeline` 导出成片或剪映草稿。改名和删除分别用 `rename_timeline` 与 `delete_timeline`。
