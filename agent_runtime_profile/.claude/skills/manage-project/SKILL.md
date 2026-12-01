---
name: manage-project
description: 项目管理工具集。使用场景：新增/修改角色/场景/道具到 project.json（经 patch_project 工具，按 table+name upsert）、级联重命名资产（rename_asset 工具）、合并同一身份被重复登记的资产（merge_asset 工具）、写顶层 settings 字段、编辑项目概述 overview，以及查询模型能力（get_model_capabilities）。分集规划不在本 skill：走 mcp__arcreel__plan_episodes / reset_episode_planning 服务端工具。
user-invocable: false
---

# 项目管理工具集

提供 project.json 的角色/场景/道具批量写入、项目级 settings 与项目概述编辑，以及视频模型能力查询。

## 工具一览

| 工具 | 功能 | 调用者 |
|------|------|--------|
| `mcp__arcreel__patch_project`（SDK tool） | 新增/修改 project.json 的角色/场景/道具（按 table+name upsert）、顶层 settings 字段或项目概述（overview 分支） | 子智能体 / 主 Agent |
| `mcp__arcreel__rename_asset`（SDK tool） | 级联重命名资产：一次改齐资产表 key、全部剧集剧本与 script_plan 草稿的名称引用（引用数组 / speaker / `@[名称]` mention）及关联文件与版本历史 | 子智能体 / 主 Agent |
| `mcp__arcreel__merge_asset`（SDK tool） | 把同一身份被登记成的两个同表资产并成一个：引用一次改指保留方，被并方的名字记为别名，或并为保留角色的衍生 | 主 Agent |
| `mcp__arcreel__get_model_capabilities`（SDK tool） | 查图像/视频模型能力（model 粒度，按项目唯一 generation_mode 解析，全项目同一口径，无需指定剧集） | **主 Agent / 任意步骤**（执行任务时自行查询） |

> 分集规划（拆集/调整）由服务端工具 `mcp__arcreel__plan_episodes` / `mcp__arcreel__reset_episode_planning` 完成，调整已规划内容走「重置 + 重新规划」，流程见 video-workflow 阶段 2。

## 角色/场景/道具写入

经 `mcp__arcreel__patch_project` 工具写入（项目名由 session 绑定，无需传参）。按 table 分别调用，
每个 entry 以 name 为键 upsert：name 不存在则新增、存在则合并改字段。**修订已有资产描述需用户显式
意图驱动**（避免静默覆盖人工编辑过的字段）。本集新出现的资产由脚本规划带出、内容确认时登记，不需要在这里预先写入。
`aliases`（别名）是字符串列表，只供脚本规划认人，不能写进引用。

```text
mcp__arcreel__patch_project({"table": "characters", "entries": {"角色名": {"description": "...", "voice_style": "..."}}})
mcp__arcreel__patch_project({"table": "characters", "entries": {"角色名": {"derivatives": {"战斗装": {"description": "换上黑色重甲，其余外观保持不变"}}}}})
mcp__arcreel__patch_project({"table": "scenes", "entries": {"场景名": {"description": "..."}}})
mcp__arcreel__patch_project({"table": "props", "entries": {"道具名": {"description": "..."}}})
mcp__arcreel__patch_project({"settings": {"episode_target_units": 1000}})
mcp__arcreel__patch_project({"settings": {"episode_target_duration": 90}})
mcp__arcreel__patch_project({"settings": {"source_language": "en"}})
mcp__arcreel__patch_project({"settings": {"audio_backend": "dashscope/qwen3-tts-flash", "narration_voice": "Ethan"}})
mcp__arcreel__patch_project({"overview": {"genre": "悬疑", "theme": "复仇与救赎"}})
```

角色条目的 `derivatives` 表登记同一角色在本体之外的另一套外观（跨场景持续存在、可由图像生成表现），
脚本里引用作 `@[角色/衍生]`。它按衍生名合并：同名改描述、新名加入、未提及的衍生原样保留（连同其资产图）。
衍生只写 `description`——相对本体的变化，图像编辑指令的口吻；资产图由生成流水线回写。
改衍生名走衍生子资源的改名端点（Web 端角色卡「衍生」浮层），`patch_project` 写新名只会新建一条。

**三种调用形态三选一**：传 `{"table", "entries"}` 走资产 upsert，传 `{"settings"}` 走顶层字段写入，
传 `{"overview"}` 走项目概述编辑；同时给出多个或都不给会被拒。`settings` 白名单字段：

- `episode_target_units`：`int >= 1` 设置 / `null` 清除。每集目标体量（按 `source_language` 解读为阅读单位），分集规划工具按它把握每集切分体量；未设置时工具按 `episode_target_duration` 经口播语速折算出等效体量，不必为了控体量而先问用户字数
- `episode_target_duration`：`10`–`600` 的整数秒设置 / `null` 清除。单集成片目标时长，脚本规划据它决定本集拆多少个分镜 / 视频单元；未设 `episode_target_units` 时分集规划也按它折算每集塞多少原文（`episode_target_units` 显式设置时以后者为准）。软目标（可被内容需要覆盖，超出只提示不阻断），仅非广告/短片项目可写，ad 项目写入会被拒（整集体量已由 `target_duration` 预算表达）
- `source_language`：`"zh" / "en" / "vi"` 设置 / `null` 清除。优先级：**用户显式配置 > 自动推断**——用户明确指定语言时即可写入（不限于 overview 跳过或失败的场景）；无用户显式确认时不要自行猜测写入，正常路径由 overview 生成自动落盘。发现显式配置与自动推断 / 源文实际语言不一致时，提醒用户（WARN）并按显式配置继续，不阻塞流程
- `brief`：字符串设置 / `null` 清除。创作诉求短文本，仅广告/短片项目（`content_mode=ad`）可写，其他项目类型写入会被拒
- `narration_delivery`：`use_tts` 使用 TTS 配音，`post_production` 使用后期配音。切换交付方式会保留项目配音设置。
- `audio_backend`：建项时省略全部配音字段即跟随全局。传入 `provider/model` 建立项目覆盖，换模型时采用新模型首个建议音色并清空配音语速。没有建议音色时，同次提交非空 `narration_voice`。单独传 `audio_backend: null` 恢复跟随全局。
- 已有覆盖可单独更新 `narration_voice` 或 `narration_speed`。配音语速传 `null` 表示使用供应商默认配音语速。
- `character_voice_binding`：`"prompt" / "reference_audio"` 设置 / `null` 清除回默认（`prompt`）。角色声音靠什么约束：`prompt` 把角色 `voice_style` 写进提示词做软约束，`reference_audio` 才把角色已设的参考音频随请求挂给视频模型换取原生音色一致。要原生一致须两件事同时成立：本项设为 `reference_audio` 且该角色配了参考音频

`generation_mode`、`grid_storyboard` 不在白名单内，`patch_project` 会拒绝写入：`generation_mode` 项目创建后不可更改，用户要求改生成方式（storyboard ↔ reference_video）时明确告知不可更改、无绕过方式；`grid_storyboard` 由用户在 Web 设置页开关，用户要求改宫格装配时指引其前往设置页操作，并告知开关只影响后续生成——已生成的分镜图不会自动失效，要按新装配方式出图须显式重新生成对应分镜。

`overview` 白名单字段：`synopsis` / `genre` / `theme` / `world_setting`，**merge 语义**（只改传入字段、
概述不存在时创建）。**修订概述需用户显式意图驱动**（避免静默覆盖人工编辑过的字段）。

工具返回会区分**新增 N 个 / 合并改字段 N 个**,并显式列出被忽略的字段（``reference_image`` /
``character_sheet`` 等系统管理字段、``type`` / ``importance`` 等已废弃字段）。结构非法（如缺
description）时不落盘并返回 `is_error: true`。
**严禁**用 Write/Edit/Bash 直接改 `project.json`——改字段走 patch_project 工具，改资产名走 rename_asset 工具，
两个资产合一走 merge_asset 工具。`patch_project` 按 name upsert，用它改名只会「新名新建 + 旧名残留」且不更新任何引用。

## 合并重复登记的资产

同一个人、地点或物件被登记成两个同表资产时（如「老王」与「王建国」），用 `mcp__arcreel__merge_asset` 把
`source` 并入 `target`。合并不可撤销，按以下顺序进行：

1. 与用户确认保留哪一个作 `target`，以及并法：同一外观并为本体（默认）；`source` 是 `target` 的另一套外观
   （如「黑衣人」是主角易容后的样子）时传 `as_derivative: true`，只适用于角色。
2. 传 `dry_run: true` 调用，把回执里按集列出的引用改写数、将过期的分镜图与视频数，以及 `source` 不保留的内容
   （描述、资产图及版本历史、声音设置、原图、参考音频）转述给用户。`source` 的描述里有 `target` 需要的信息时，
   一并问用户是否先经 `patch_project` 补进 `target`。
3. 得到用户同意后，去掉 `dry_run` 再调用一次执行。

## 查视频模型能力

查询当前项目的视频能力，无需传参数。

```text
mcp__arcreel__get_model_capabilities({"media_type": "video"})
```

- **分镜图生视频**：`supported_durations` 是模型公布的全部档位。选档、固定时长和尾帧限制见 `.claude/references/generation-modes.md` 的「视频规格」。
- **旁白/解说和剧情演绎的参考生视频**：规划新单元时按是否有参考图选择 `reference_unit_durations.with_references` 或 `.without_references`。已有单元以 `units[unit_id].allowed_durations` 为准，`problems` / `unavailable_references` 说明引用与执行时可用图片不符。无图档位为 null 时按同对象的 `problem` 修复，不借用带图档位。端点固定时长时，空档位合法，查看对应 `*_endpoint_fixed` 与原因。
- **广告/短片的参考生视频**：使用剧本模型允许的正整数编排时长，由生成预检投影为申请档位。该模式不返回 `reference_unit_durations`。

`max_reference_audio_count` 为当前视频模型的参考音频段数上限（null 为未收录，0 为不接受参考音频）。`voice_consistency` 为 `native`、`requested_generate_audio` 为 true 且上限大于 0 时，参考生视频规划中的每个视频单元按角色本体去重后的说话人数不得超过该值；超出时拆分镜头。其余情况不加此约束。

先满足模式的硬约束，再按 `episode_target_duration`（单集软目标）与 `default_duration`（单个分镜的默认偏好）安排节奏。内容装不下时重新拆分。项目未找到或能力无法解析时，按工具返回的结构化问题处理。
