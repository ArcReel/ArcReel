---
name: generate-storyboard
icon: clapperboard
description: 逐张或用宫格制作分镜图，选尾帧，生成分镜图生视频或参考生视频，审片、重做指定镜头或接续中断批次。
---

# 分镜与视频生成

从 `mcp__arcreel__get_project_context` 定位目标集与缺口。按委托决定做到预览、出图还是视频。只要分镜图时无需视频模型。接续任务先查回执。

## 先看这一镜怎么接

用 `mcp__arcreel__get_episode_script` 连读前后镜。设定图负责不变的外貌，本镜要明确景别、机位、动作起止、视线与轴线。反打时两人应看向相反方向。核对道具在哪只手、伤痕和衣服状态、主光方向及换场时的光线变化。每镜要能独立生成，不假设模型看过上一镜。

用 `mcp__arcreel__get_model_capabilities` 核对实际模型的时长档位和参考素材上限，用 `mcp__arcreel__get_prompt_preview` 查看最终提示词与引用。自然语速只给出时长下限，给动作、停顿和反应留足时间。超限先去掉不出镜的引用或按节拍拆镜。

- **分镜图生视频**以本镜分镜图作首帧。核对出场字段和商品参考，再决定逐张出图还是宫格。尾帧用 `mcp__arcreel__manage_end_frame` 选择，添加后重新核对可选时长和运动方向。
- **宫格**适合同场景、同光线的剧情或旁白。用 `mcp__arcreel__estimate_generation` 预览 `target="storyboards"`、`storyboard_method="grid"` 的实际分组，核对格数、参考图总量与换场边界。只要分组方案就返回预览。出图后用 `mcp__arcreel__list_grids` 核对待切联合图，逐格检查镜号、串图、裁切和人物方位。创作者可在分镜舞台审阅整张联合图。整张不合适时保留待审，提示可点「不采用」将未切分的联合图及其版本移入项目回收站。委托包含落格且决定采用这张图时，向 `mcp__arcreel__split_grids` 传 `grid_ids`，一次为脚本中仍存在的所有对应镜头新增分镜图版本。
- **参考生视频**直接从正文取材，跳过分镜图与尾帧。核对画面中 `@[名称]`、`@[场景/变体]` 或 `@[角色/造型]` 的实际参考图，单独检查 `<say who="角色">台词</say>` 的音色与发声顺序，后期旁白留在独立 `voiceover` 字段。支持多切与多参考音画绑定时，可在一镜内按抢话、停顿、反应连续切换机位。检查切点前后口型、视线与声音归属。

## 提交与看样

用 `mcp__arcreel__estimate_generation` 核对可做、跳过和受阻的镜头、分组与费用。预检不扣费。用 `mcp__arcreel__submit_generation` 提交对应的 `submit_arguments`。跨档时长要核对编排秒数、实际申请档位和费用，获授权的映射按原值带回 `confirmed_request_durations`。已有 `stale` 产物仍可用。只有委托重做时才点名并用 `force=true`。

若 `mcp__arcreel__get_model_capabilities` 显示当前视频模型 `draft.supported=true`，可先传 `draft=true` 生成低成本样片，结合后台评估（`evaluation`）与 `mcp__arcreel__inspect_media`/`mcp__arcreel__evaluate_media` 审片筛选；通过后用 `mcp__arcreel__list_resource_versions` 确认样片的 `video_stage.draft_status` 与剩余有效期，再调用 `target="video_upgrades"`（可按需指定 `unit_ids`、`source_versions` 与目标 `resolution`）一键升级为高清正片。转正片为独立付费生成，过期或归属变更时重新生成。

先审关键镜头再扩批。读唤醒摘要中的 `evaluation`，用 `score`（0 到 100 分）安排复查顺序。复查标有 `auto_selected` 的版本，留意 `low_confidence` 和 `coverage` 中未核实的台词。若 `evaluation_state` 或 `selection_state` 为 `pending`，稍后用 `mcp__arcreel__list_resource_versions` 免费查询。

用 `mcp__arcreel__inspect_media` 复查低分版本、缺少评估的镜头和关键剧情或商品镜头。对照设定图检查身份和动作连续性，用原图核对商品标识，抽看视频开头、切点与结尾。比较候选时可用 `mcp__arcreel__evaluate_media` 逐镜提问，如「递出钥匙的是姐姐吗？」调用可能收费。有角色台词时逐句核听原声。静音或缺音轨要报告，只有联系表或无法核听时标明「音频未核实」。

切分后若只有个别镜头有瑕疵，按委托对该镜做图片编辑，或改稿后单镜重新生成。图片编辑用 `target="image_edits"`、`resource_type="storyboard"`，传入 `episode_id`，在 `edits` 中填写镜号 `id` 和修改要求 `instruction`。换版前核对其他剪辑时间线的引用。调整入出点前按[审片与选版](../edit-video/SKILL.md#审片与选版)核对版本、画面和原声。

## 按回执恢复

保存 `generation_batch` 的 `batch_id`。内嵌会话由服务端唤醒，外部宿主按 `poll_after_seconds` 调 `mcp__arcreel__get_generation_status` 到 `done=true`。中断后先查该批次，未知批次可省略 ID 查在途任务。按 `generation_result` 逐项核对成功、跳过、受阻和失败，不能凭摘要重跑整批。

任务状态、供应商是否已受理、产物是否可用是三件事。`provider_checkpoint.submitted=true` 且终态不明时，重发可能重复扣费。即使本地缺片也要先查清原任务。按每项 `problem.action` 处理。

| action | 下一步 |
| --- | --- |
| `wait_for_task` | 等已有任务结束，保留原任务 ID；若需取消仍在排队的任务或批次，用 `mcp__arcreel__cancel_generation`，绝不重复扣费。 |
| `retry_artifact_download` | 用 `mcp__arcreel__retry_task_download` 接续原任务取件，禁止重新付费生成。 |
| `retry` | 只补发允许重试的 ID，视频用 `unit_ids` 和 `force=false`。 |
| `fix_input`、`generate_dependency`、`replan_unit` | 修输入、补依赖或重排该镜后重新预检。 |
| `confirm_request_duration` | 核对档位与授权，带回预检映射。 |
| 其他或未知 | 按错误说明处理配置、升级或产物状态，未查清前不重发。 |

宫格按镜号核账，`grid_ids_awaiting_split` 中的联合图先审再切。只把需要创作者判断的差异、受阻原因和可能新增的费用交给创作者决定。
