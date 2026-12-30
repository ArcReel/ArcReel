---
name: generate-assets
icon: users
description: 登记角色、造型、场景、道具与商品，复用、生成、审阅或修正设定图，制作角色声音样例。
---

# 资产设定

## 写镜头前先定基准

用 `mcp__arcreel__get_project_context` 读取项目资产和故事设定。按原文或创意列出反复出现的对象，先查同名、别名和已有造型。可复用全局资产时用 `mcp__arcreel__list_global_assets` 查找，核对重名处理后用 `mcp__arcreel__apply_global_assets` 引入。用 `mcp__arcreel__upsert_project_assets` 登记缺少的资产和造型，再让各集引用同一登记名。整理已有资产时，用 `mcp__arcreel__rename_asset` 统一改名并同步脚本引用，用 `mcp__arcreel__merge_asset` 合并重复资产，用 `mcp__arcreel__delete_asset` 移入回收站；查看或导入项目素材库文件用 `mcp__arcreel__list_materials` / `mcp__arcreel__import_material`。

每条描述都要让画师能据此复原对象。写清可辨认、能跨镜复用的特征。

- 角色写体态、脸型、五官、发型、服装与标志配饰。跨场反复出现的变装登记为衍生造型，写清相对基础造型的变化和沿用之处。泪痕、湿发、袖口血迹等临时状态写进受影响的每一镜。
- 场景定门窗、出入口与行动路线的相对位置，给出固定地标、主光方向与材质。写正反打前先能说清两人各自看向哪边。
- 反复使用的反打、局部或不同时段登记为场景变体。在 `scenes` 表的本体条目下写 `derivatives`，如 `{"客厅":{"derivatives":{"反打":{"description":"从窗边朝门口拍，保留沙发与门的相对位置"}}}}`。变体图只参考本体场景图，先生成本体。分镜图生视频在场景列表写 `客厅/反打`，参考生视频只在正文写 `@[客厅/反打]`。
- 道具给出与手或环境相比的大小、形状、材质、磨损与开合结构。商品对照原图锁定比例、包装文字、配色和商标。缺少必要原图时请创作者在工作台上传，不凭空补品牌信息。

## 补图与审图

1. 用 `mcp__arcreel__get_asset_sheet_status` 区分缺图、描述已改和依赖受阻。只登记设定时在此交付。需要出图时用 `mcp__arcreel__get_prompt_preview` 核对关键资产，先保证基础造型可用。声明过的原图不可读时先修复输入。
2. 按委托用 `mcp__arcreel__estimate_generation` 预检、`mcp__arcreel__submit_generation` 提交 `asset_sheets`。默认补缺，点名重画才指定 `unit_ids` 和 `force=true`。基础图失败会阻塞衍生造型或场景变体。中断按 [生成回执](../generate-storyboard/SKILL.md#按回执恢复) 处理。
3. 读唤醒摘要中的 `evaluation`。先看 `score`（0 到 100 分）较低或标有 `low_confidence` 的版本，查看 `auto_selected` 是否标记了自动优选，再用 `coverage.references_attached` 核对实际附上的参考图数量。若 `evaluation_state` 或 `selection_state` 为 `pending`，稍后用 `mcp__arcreel__list_resource_versions` 免费查询。用 `mcp__arcreel__inspect_media` 对照原图复查低分版本和所有关键资产，核实各视角与衍生造型的身份、场景方位和道具尺度。联系表按编号比对，五官、手部、文字和商标放大看。本地模型能读图时直接看原文件。比较候选时可用 `mcp__arcreel__evaluate_media` 追加具体问题，如「瓶盖和原图一样是银色吗？」调用可能收费。优先换用合格候选，指出具体对象、版本和未核实的细节。
4. 描述、画风或参考图变化后，核对 `mcp__arcreel__get_asset_sheet_status` 返回的原因、文本和图片快照。若旧图仍符合全部依据，向 `mcp__arcreel__keep_asset_sheet` 传回同一行的 `unit_id` 和 `keep_token`。去杂物等局部改动用 `image_edits`，不会改变描述。长期变更先修订设定，再对需要的对象重画。旧版更合适时用 `mcp__arcreel__list_resource_versions` 比较，再用 `mcp__arcreel__restore_resource_version` 切回。

全局资产库只在本地复用。供应商素材库会把图片发到第三方，解除关联后远端仍保留。遇到审核拒绝或关联异常，先用 `mcp__arcreel__query_provider_assets` 核对实际输入与状态。原图有问题就修图或换图，处理中就等待。入库、解除关联与付费重生成分别按委托和权限处理。

## 角色声音

用 `mcp__arcreel__generate_character_voice_sample` 生成候选。仅要求试听时保留候选，说明如何在工作台试听。委托采用指定样例时，用成功任务的 ID 调用 `mcp__arcreel__confirm_character_voice_sample`，这会替换角色现有参考音频。需要音画绑定时，再核对项目设置和视频模型支持的参考音频数。
