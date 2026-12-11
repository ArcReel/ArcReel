---
name: generate-script
description: 单集脚本规划、内容确认、创建空白脚本与提示词编写。调用项目文本模型生成或修改 script_plan，确认转为正式脚本，或为正式脚本待编写条目补出 image_prompt / video_prompt（广告项目尚无正式脚本时整份生成）。
user-invocable: false
---

# 脚本规划与提示词编写

涵盖单集脚本准备全链路：脚本规划（`generate_script_plan` / `patch_script_plan`）、内容确认（`confirm_script_review`）、从空白建正式脚本（`manage_episode`），以及视觉层提示词编写（`generate_episode_script`）。模式与骨架对应关系见[内容与生成模式参考](../video-workflow/references/generation-modes.md)。

## 1. 脚本规划与内容确认（旁白 / 剧情）

- **首次生成或整集重做**：按 `get_workflow_plan` 的 `next_action.args.episode_id` 调用 `mcp__arcreel__generate_script_plan({"episode_id": N, "instructions": ...})`（无附加指令时省略 `instructions`），服务端自行读取项目配置、分集原文与模型能力。若 `next_action.args` 含 `expected_stale_script_plan_revision`，重建完成后必须调用 `mcp__arcreel__complete_script_plan_rebuild`。
- **局部修改未确认规划**：先调 `mcp__arcreel__get_script_plan_content` 取正文、`revision` 与确认阻断项，再调 `mcp__arcreel__patch_script_plan` 增量修改（修改资产处理决定用 `set_new_assets`；调时长先查 `mcp__arcreel__get_model_capabilities({"media_type": "video"})`）。
- **内容确认**：三种结构化规划（`drama` / `narration` / `reference_video`）均须显式确认才转为正式脚本。先向用户展示 `new_assets` 处理决定，获同意后调 `mcp__arcreel__confirm_script_review({"episode_id": N})`。若该集已有正式脚本（整集重做），先将 `script_overwrite_required` 的丢失清单转述给用户，获同意后再传 `overwrite_revision` 确认。
- **从空白开始**：无原文或手写剧本时，调 `mcp__arcreel__manage_episode({"action": "start_blank_script", "episode_id": N})` 创建空白正式脚本（已有正式脚本返回 `blank_script_formal_exists`），随后经 `mcp__arcreel__patch_episode_script` 插入条目。

## 2. 提示词编写与广告整份生本

通过 `mcp__arcreel__generate_episode_script` 为正式脚本补充视觉层；广告/短片项目尚无正式脚本时，同一工具按 `brief`、`products` 与 `target_duration` 直接整份生成正式脚本并登记 `new_assets`。

```text
mcp__arcreel__generate_episode_script({"episode_id": N})
mcp__arcreel__generate_episode_script({"episode_id": N, "instructions": "<附加指令原文，可选>"})
mcp__arcreel__generate_episode_script({"episode_id": N, "dry_run": true})   # 仅预览发送给文本模型的完整 prompt
```

- 参考生视频提示词编写逐单元校验并落盘；部分失败返回 `outcome: "partial"`、`written_ids` 与 `failed_units`，可点名重写或经 `mcp__arcreel__patch_episode_script` 修正失败单元。
- 正式脚本不包含顶层 `generation_mode` 字段（生成模式由 `project.json` 决定）；条目数与总时长读时计算，不落盘。

### 补充提示词（`author_prompts`）

正式脚本中带待编写标记的条目（内容确认转入或手动新增）尚未生成视觉层。工作流计划的 `next_action.type` 为 `author_prompts` 时，`requested_ids` 即为待编写条目列表；不传 `entry_ids` 即编写全部待编写条目：

- **默认补缺**：图片提示词与视频提示词各自判断，已有内容（含手写）原样保留，只补缺失侧；参考生视频展开待编写单元正文。
- **`entry_ids` 仅划定范围**：点名条目同样走补缺，视觉层已齐的跳过并在回执中列出。
- **`rewrite: true` 显式重写**：仅在用户明确要求覆盖已有视觉层时传入（正文、备注与已生成产物保留）。会覆盖已有内容时返回 `prompt_overwrite_required` 与服务端丢失清单，须转述给用户并获同意后再以 `params.prompt_overwrite.revision` 作为 `overwrite_revision` 重新提交。
- 参考生视频预检不通过时返回 `prompt_authoring_dialogue_overload` 或 `prompt_authoring_unit_invalid`（`action: "fix_input"`）：按 `params.position`（向用户称「视频单元 N」）说明原因，用 `mcp__arcreel__patch_episode_script` 调整正文或时长后再编写，不要原样重试。

### 广告/短片整份重做（`regenerate`）

用户要求整份重做广告正式脚本时传 `regenerate: true`：

```text
mcp__arcreel__generate_episode_script({"episode_id": N, "regenerate": true, "instructions": "<可选>"})
```

已有正式脚本时工具返回 `script_overwrite_required` 与丢失清单，转述给用户获同意后再带 `overwrite_revision` 重试。上一次登记的资产保留。若产出违约返回 `ad_script_rejected`，原正式脚本与资产不变，向用户说明原因并按需补充 `instructions` 后重试。
