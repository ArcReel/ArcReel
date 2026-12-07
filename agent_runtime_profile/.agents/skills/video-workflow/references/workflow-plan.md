# 工作流计划契约

`mcp__arcreel__get_workflow_plan` 是编排的**唯一权威入口**，返回一份只读计划：内容现状、AI 操作准入、有序步骤、活跃任务、视频整批准入判定，以及宿主无关的建议下一步。

从 `steps[]` 读取当前模式下适用的步骤、顺序与进度，按 `next_action` 与 `status.operations` 执行。计划及其内嵌状态的 `schema_version` 均为 `3`。`status.artifacts.asset_sheets`、资产步骤与活跃资产任务仅覆盖目标集正式脚本引用的资产；查看全项目资产图状态调用 `mcp__arcreel__get_asset_sheet_status`。

## 查询

```text
mcp__arcreel__get_workflow_plan({
  "episode_id": X,                               // 可选：目标集的集 ID
  "confirmed_request_durations": {"E1U1": 8}    // 可选：用户已确认的逐视频单元申请档位
})
```

两个字段仅对本次查询生效，服务端不持久化；重查时必须原样带上仍然有效的选择。旁白交付方式由服务端从项目设置读取，不在查询入参中传递。

调用时机：进入工作流、用户询问进度或要求继续、以及**每次推进或变更状态的工具或子智能体完成后（不含 `get_workflow_plan` 查询本身）**。不得用本地目录探测或对话记忆覆盖服务端计划结论。

## 点名操作与推进下一步

- **用户点名操作**（如「规划第 2 集脚本」「补齐提示词」）：查计划后看 `plan.status.operations[操作]`。`admitted` 时直接执行（即使 `next_action` 指向别处）；`refused` 时转述 `reason` 与补齐方式；`not_applicable` 时说明本项目不适用。未列入 `operations` 的操作以对应工具入口的准入返回为准（被拒返回 `operation_not_admitted` 及 `params.reason`）。
- **用户要求继续 / 下一步**：按 `next_action` 执行。`next_alternatives` 非空表示此处存在**分岔**（如无集原文时「建空白脚本」与「补集原文后规划」并列），将 `next_action` 与备选项一并呈现给用户选择。

## 关键字段

| 字段 | 含义 |
| --- | --- |
| `steps[]` | 有序步骤；`id` 为稳定步骤名，`state` ∈ `completed` / `ready` / `active` / `blocked` / `pending` / `skipped`，`required=false` 表示当前模式组合下不适用 |
| `steps[].action` | 该步骤自身的受控动作（可为 `null`） |
| `steps[].artifacts` | 产物时效快照：`current_ids` / `stale_ids` / `missing_ids` 及集合级 `state`（`current` / `stale` / `partial` / `missing` / `blocked` / `not_applicable`；`blocked` 无逐 ID 桶） |
| `steps[].tasks[]` | 该步骤排队与运行中的任务，含 `unit_id`、`task_id`、`status`、`provider_checkpoint`（`submitted`） |
| `steps[].admission` | 视频步骤的整批准入判定 |
| `steps[].problems[]` | 该步骤逐条问题，含稳定 `code`、闭集 `action`、`unit_id` 与 `params`；视频整批准入的逐单元问题在 `steps[].admission.units[]` |
| `problems[]` | 项目级问题（如数据升级失败），不与步骤问题重复 |
| `blockers[]` | 项目整体阻断（升级失败、元数据或产物清单不可读、模式非法），含 `code` / `path` / `reason` |
| `status.issues[]` | 内容级数据问题（脚本损坏、字段非法、资产损坏等），仅阻断依赖该内容的操作 |
| `status.content` | 内容现状：集数、源文在场情况、正式脚本状态（`present` / `absent` / `invalid`）与条目数、待编写条目、需重规划单元、缺图引用资产、`episode_plan_stale` |
| `status.operations` | 列出的 AI 操作结构准入（`admitted` / `refused` / `not_applicable`）与稳定 `reason` |
| `status.target` | 目标集定位：`episode`（集 ID）、`script`（相对项目根路径 `scripts/episode_{id}.json`）、`script_filename`（裸文件名 `episode_{id}.json`，供 MCP 工具 `script` 参数使用）、`source` |
| `next_action` | 建议下一步（`type`、`args`、`requested_ids`）；`requested_ids` 为 `[]` 时省略工具 ID 参数，绝不原样传空数组 |
| `next_alternatives[]` | 分岔备选动作 |

`blockers` 非空时说明阻断原因并暂停制作（升级失败时可按「数据升级失败：修复后重试」先用受控修复通道工具修好违约项，再调用 `retry_project_migration`）。`next_action.type == "none"` 且 `edit` 步骤为 `completed` 表示查询范围内每集均至少有一条剪辑时间线，工作流已完成；其余无阻断的 `none` 情况如实报告 `status.issues` 与 `status.content`。

## 数据升级失败：修复后重试

当项目数据升级（含产物补录）未完成时，`blockers[]` 与 `problems[]` 返回 `code == "project_migration_failed"`，`next_action.type == "retry_project_migration"`，`details[]` 逐条列出 `episode` / `file` / `violation`。

1. 将 `details[]` 逐条转述给用户（集号换算为 `episodes[]` 播出位置与标题）。
2. 阻断期仍可用的修复工具：`mcp__arcreel__patch_project`、`mcp__arcreel__patch_episode_meta`、`mcp__arcreel__rename_asset`、`mcp__arcreel__merge_asset`；`patch_episode_script` 与所有生成工具均被拒绝。先修可经修复通道处理的条目，够不着的违约如实告知用户，严禁直接写正式文件。
3. 调用 `mcp__arcreel__retry_project_migration`（幂等）；成功返回最新制作计划并解除阻断，失败按新明细继续或如实停止。

## 受控动作表

| `next_action.type` | 执行入口 |
| --- | --- |
| `collect_project_input` | 补充项目输入：旁白/剧情经 `mcp__arcreel__upload_source`（或在 Web 上传）登记源文；广告/短片经 `mcp__arcreel__patch_project` 写 `brief` 或请用户在 Web 上传商品原图 |
| `create_episode` | 调用 `mcp__arcreel__manage_episode({"action": "create", ...})` 新建集（可带 `title` / `hook` / `source_text` / `source_kind` / `after`） |
| `draft_selling_points` | 用户要求时起草商品卖点，经 `mcp__arcreel__patch_project` 写回（广告/短片） |
| `reset_episode_planning` | 调用 `mcp__arcreel__reset_episode_planning`，按 `next_action.args` 原样传参（无 `episode_id` 即全量重置） |
| `plan_episodes` | 调用 `mcp__arcreel__plan_episodes` |
| `prepare_script_plan` | 读取 `next_action.args.episode_id`、`script_plan_kind` 与 `required_artifact`（不要自行按模式反推），调用 `mcp__arcreel__generate_script_plan({"episode_id": N, ...})`；局部修改用 `mcp__arcreel__get_script_plan_content` + `mcp__arcreel__patch_script_plan` |
| `start_blank_script` | 调用 `mcp__arcreel__manage_episode({"action": "start_blank_script", "episode_id": N})` 创建空白正式脚本，随后用 `mcp__arcreel__patch_episode_script` 插入条目 |
| `provide_episode_source` | 经 `mcp__arcreel__edit_source_text`（传入 `episode_id`）或 `mcp__arcreel__upload_source`（`role="episode"`）补齐集原文，随后即可规划脚本 |
| `confirm_script_plan` | 取得用户同意后调用 `mcp__arcreel__confirm_script_review` |
| `generate_script` | 调用 `mcp__arcreel__generate_episode_script`（见 [generate-script](../../generate-script/SKILL.md)） |
| `add_script_items` | 正式脚本为空：经 `mcp__arcreel__patch_episode_script` 插入条目，或由用户在 Web 时间线添加 |
| `author_prompts` | 调用 `mcp__arcreel__generate_episode_script`（省略 `entry_ids` 补齐全部待编写条目，见 [generate-script](../../generate-script/SKILL.md)） |
| `generate_asset_sheets` | 调用 `mcp__arcreel__generate_assets({"episode_id": <args.episode_id>})` 一次生成本集引用且缺图的全部资产；缺 `description` 记为 `blocked` 时依据原文写描述并经 `mcp__arcreel__patch_project` 补齐后重试（无依据时向用户确认或请用户在 Web 上传原图）；衍生缺本体图时先补齐本体 |
| `generate_storyboards` | 调用 `mcp__arcreel__generate_storyboards`，点名时传 `segment_ids`（补缺省略） |
| `generate_grid` | 调用 `mcp__arcreel__generate_grid` 且省略 `scene_ids`（补缺）；联合图就绪并经用户审阅同意后调用 `mcp__arcreel__split_grids` |
| `repair_video_units` | `mcp__arcreel__get_episode_script` + `mcp__arcreel__patch_episode_script` 一次改完，再按需点名重做 |
| `patch_episode_script` | 直接用 `next_action.args` 提供的 `base_revision` 与逐条 `problems` 调用一次 `mcp__arcreel__patch_episode_script` 批量修正 |
| `confirm_request_duration` | 按 `admission.confirmation.tiers[]` 展示涉及单元与费用，获确认后带 `confirmed_request_durations` 重查计划与提交生成 |
| `generate_videos` | 调用 `mcp__arcreel__generate_videos`（见 [generate-video](../../generate-video/SKILL.md)） |
| `wait_for_task` | 有在途任务，不入队新任务；等待后复查计划（外部 MCP 按 `poll_after_seconds` 轮询至多 `max_poll_attempts` 次） |
| `create_edit_timeline` | TTS 项目若缺旁白先补齐，再调用 `mcp__arcreel__manage_timeline({"action": "create", "from": "script", "episode": <args.episode_id>, "name": "完整版"})`，随后按 [edit-video](../../edit-video/SKILL.md) 剪辑 |
| `retry_project_migration` | 按「数据升级失败：修复后重试」修复后调用 `mcp__arcreel__retry_project_migration` |
| `none` | `blockers` 非空时停止并报告；`edit` 为 `completed` 时流程完成；其余报告 `status.issues` 与 `status.content` |

### 整批被拒时交回的逐问题动作

视频整批准入被拒时，计划会将首个问题的 `action` 直接作为 `next_action.type` 返回，并在 `next_action.args.admission` 附完整准入结论。逐单元处理方式一律按 `problems[].action` 执行：

| `next_action.type` | 执行入口 |
| --- | --- |
| `fix_input` | 按 `detail` 定位不合法的剧本或声明，经 `mcp__arcreel__patch_episode_script` 修正后重查 |
| `replan_unit` | 按 `repair_video_units` 修改该视频单元正文或编排时长 |
| `generate_dependency` | 先补齐缺失的上游依赖（如资产图或分镜图）再重查 |
| `configure_default_model` | 引导用户在 Web「全局设置 → 默认模型」配置默认模型（或经 `mcp__arcreel__patch_project` 为本项目设置模型覆盖） |
| `configure_provider` | 当前供应商或档位不支持本次请求：告知用户具体缺口，可通过 `mcp__arcreel__patch_project` 调整项目模型配置或在 Web 更换供应商，不要原样重试 |
| `repair_artifact_state` | 产物状态不可读：报为独立缺口，绝不当作缺失重新生成 |
| `retry` | 说明原因并获用户同意后可安全重发同一请求 |
| `retry_artifact_download` | 产物已在供应商侧完成仅取件失败：调用 `mcp__arcreel__retry_task_download({"task_id": "<task_id>"})` 原地接续下载，**严禁新建付费生成任务** |

## 旁白交付与整批准入

- **旁白交付**：`post_production`（后期配音）与 `use_tts`（TTS 配音）是项目设置，可经 `mcp__arcreel__patch_project` 修改；视频申请档位、准入与费用与旁白交付方式无关。旁白配音不阻断视频生成；TTS 项目在首次自动剪辑前补齐缺失配音（项目选择 TTS 即已授权），`stale` 配音仅在用户要求时重合成。
- **视频整批准入（全有或全无）**：`steps[].admission.decision` 为 `admitted` 时整批入队；为 `blocked` 或 `confirmation_required` 时**一个任务都不入队**。唯一例外是参考生视频参考图超限（`video_reference_images_exceeded`），该单元单独记 `blocked`，其余目标仍按全有或全无判定。
- 被连带扣下的单元带 `generation_batch_admission_withheld` 与 `blocked_unit_ids`——如实说明因果，**不要拆成小批先跑通过的那一半**；修掉被拒单元后整批重来。
- 四条状态轴与逐 ID 分账读法见[生成结果契约](generation-results.md)。
