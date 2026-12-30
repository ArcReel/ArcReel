---
name: generate-script
icon: file-text
description: 从灵感、小说、剧本或广告简报起稿，切分整本原文，续写或修订分集脚本、镜头、台词与视觉提示词。
---

# 脚本创作

用 `mcp__arcreel__get_project_context` 核对创作类型、生成方式、播出顺序和已有进度。按委托决定交付大纲、本集原文、正式脚本还是局部修订。把已启用的改编、流派或模型专项技能用于相应段落，保留作者指定的情节、台词和手写提示词。写稿无需先配置视频模型。

## 定好本集要拍什么

- 一句灵感也能直接写镜头。抓住主角此刻想做的事、阻力与结尾变化。没有目标集就用 `mcp__arcreel__manage_episode` 建集。没有原文时不虚构原文摘录或定位，也不强制先写小说。作者要正文时再写本集原文。广告固定第 1 集，以简报中的受众、商品卖点和行动号召安排 `target_duration`。
- 原文可用 `mcp__arcreel__upload_source` 导入。整本用 `mcp__arcreel__read_source_window` 逐窗读到完整转折，用 `mcp__arcreel__cut_episodes` 提交分集切点，再读新窗口。单集用 `mcp__arcreel__get_episode_source` 读取，改原文用其修订号调用 `mcp__arcreel__edit_source_text`。改编留在脚本里。
- 多集先用 `mcp__arcreel__get_project_context`（`section="project", detail="full"`）读取共享 `project.json` 的资产表。用 `mcp__arcreel__get_episode_script` 读上一集末尾两三镜，接住未完成的动作、造型、人物关系和悬念。并行写独立分集前，主会话先串行登记共享新资产，再用可用的 `delegate_task` 分派。依赖前集新结尾的部分等交接后写。
- 落第一镜前按 [资产设定](../generate-assets/SKILL.md) 核对常驻角色、衍生造型、场景、道具和商品。用 `mcp__arcreel__upsert_project_assets` 补全基准视觉描述，沿用已有登记名。临时状态留在镜头里。登记不等于委托付费出图。

## 第一遍，按戏剧动作分批写入

一镜承载一个完整动作或一组紧密相连的反应。按意图变化、信息揭示和视点转移切镜，不按原文标点逐句切。心理与抽象叙述只选一种表达。比如「她不再信他」可拍成她把备用钥匙收回口袋。若保留讲述者这句旁白，画面就给出另一条线索。严禁动作和旁白复述同一信息。

镜头时长要装得下起势、动作、停顿与反应。按自然语速说完台词只是下限。用 `mcp__arcreel__get_model_capabilities` 核对当前模型、参考素材与可选时长，容不下就沿节拍拆镜。按项目语言写具体画面，逐镜交代景别、机位、轴线两侧的视线和光影衔接。上镜淋湿的衣服、换手的钥匙，在下镜继续写清。

### 分镜图生视频

`image_prompt` 写可独立成图的首帧，`video_prompt` 写随后发生的动作、运镜与角色现场台词。用出场字段绑定资产。引用已登记的视角时，在镜头的 `scenes` 列表写 `场景/视角`，在 `image_prompt` 写 `@[场景/视角]`。每镜只承载角色现场台词、后期旁白或无声之一。

- 剧情 `scenes[]` 在 `video_prompt` 的对应动作节拍处行内写 `<say who="角色">台词</say>`，后期叙述者旁白写进独立的 `voiceover` 字段。画外开口的角色同样用 `<say who="角色">台词</say>`，不出镜就不加入 `characters_in_scene`。`source_text` 只供对照。
- 旁白 `segments[]` 的 `novel_text` 整段由叙述者朗读，不写角色台词；让画面补足讲述之外的信息。
- 广告 `shots[]` 的口播写入 `voiceover_text`；纯角色演绎无口播的镜头可将 `voiceover_text` 置空并在 `video_prompt` 行内写 `<say who="角色">台词</say>`，按商品原图核对外形与包装。

### 参考生视频

在 `video_units[]` 的 `text` 里组织画面调度、切镜与角色现场台词，把后期叙述者旁白写入独立的 `voiceover` 字段。正文里的 `@[资产]`、`@[场景/视角]` 或 `@[角色/造型]` 只表达画面出镜并附带参考图；`<say who="角色">台词</say>` 填基础角色名，表达角色发声与音色绑定。角色出镜说话时在动作里写 `@[角色]` 或 `@[角色/造型]` 并紧跟动作写 `<say who="角色">台词</say>`；纯画外音角色只写 `<say who="角色">台词</say>`，不写 `@[角色]`。一镜只选角色发声、后期旁白（`voiceover`）或无声之一。

启用多切技能，或模型支持单镜多切与多参考音画绑定时，把同场对手戏写成连贯的正反打。例如「中景，@[阿岚] 从画左伸手，<say who="阿岚">钥匙呢？</say> 切近景，@[陈川] 望向画左，手指扣紧口袋，<say who="陈川">丢了。</say>」核对声音绑定和参考素材上限。未启用多切技能且能力不明时按单一机位拆开，不假定支持多切。

### 保存与续写

用 `mcp__arcreel__get_episode_script` 核对已写镜头和修订号。长集每完成一个戏剧段落就调用一次 `mcp__arcreel__patch_episode_script`，`append` 传 `operations: [{"op": "append", "items": [...]}]`（字段名是 `items` 不是 `item`，时长字段为 `duration_seconds`），追加完整镜头以避免整集 JSON 在一次回复中截断。下一批用刚返回的修订号。中断或冲突先重读，只补缺口。局部修订按稳定镜头 ID 调用 `update`，改短字段用 `fields`，微调长提示词或单句 `<say>` 用 `replacements`（按 `old_text` 精确替换一次）；整集覆盖只在委托重做时单独提交 `replace`。

## 第二遍，通读整集再改重头戏

读回落盘的整集，连看开场、转折和结尾。第一镜是否给出值得追问的动作？连续同景别是否遮住了关键反应？冲突升级时谁先看见、谁还不知道？把重头戏中笼统的情绪改成表演、停顿、视线或切点，用 `update`（`fields` 或 `replacements`）局部写回。对照原文逐句核对发声顺序、说话人、遗漏和重复，再用 `mcp__arcreel__get_prompt_preview` 抽查关键镜头的最终提示词与参考图。交代改动的镜号和仍无法核实的内容。
