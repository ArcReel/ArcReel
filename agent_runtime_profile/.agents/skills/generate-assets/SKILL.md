---
name: generate-assets
description: 为角色、场景、道具、商品及角色造型生成、审阅、局部编辑或沿用设定图，处理商品原图保真、两步角色声音样例与本地全局资产库复用。当用户要补齐或重画设定图、核对描述已改资产、管理角色造型或制作角色声音样例时使用。
---

# 资产设定图与角色声音

为角色、场景、道具、商品及角色造型维护设定图与声音绑定，保证跨镜头视觉与听觉一致。先用 `mcp__arcreel__get_project_context` 或 `mcp__arcreel__get_asset_sheet_status` 核对当前缺口；空资产分类是合法状态。

## 编写描述与输出布局

所有资产 `description` 使用连贯叙事段落，不堆砌关键词列表。最终送模提示词由服务端拼装，生图前可用 `mcp__arcreel__get_prompt_preview` 核对逐字提示词。

| 资产类型 | `description` 重点 | 设定图输出布局 |
| --- | --- | --- |
| **角色（`character`）** | 年龄、体态、五官、发型、服饰与气质；角色造型只写相对基础造型的变化 | 横版 16:9 纯白背景三视图（正面 / 90° 侧视 / 背面水平排列），三视图一致 |
| **场景（`scene`）** | 空间形态、光线、氛围与跨镜头可辨识的标志特征 | 横版 16:9 单张环境全景建立镜头 |
| **道具（`prop`）** | 尺寸、材质、纹样与辨识细节 | 横版 16:9 纯净浅灰背景单张道具图 |
| **商品（`product`）** | 外观、品牌文字、配色、材质、比例与结构 | 横版 16:9 纯净浅灰背景、均匀棚拍布光单张商品图 |

## 商品保真（广告项目）

- 用 `mcp__arcreel__upsert_project_assets`（`table="products"`）登记商品描述与卖点。缺少商品原图时，请作者在 Web「资产」中打开商品上传原图；没有商品时按简报直接创作。
- 生成分镜图或参考生视频前，若商品已有设定图，请作者在「资产」中对照原图确认一致；仅有商品原图时可直接继续。
- 分镜图生视频按 `products_in_shot` 自动注入商品参考，提示词用 `@[商品名]` 指认即可；参考生视频按正文 `@[名称]` 首次出现顺序装配参考图（商品缺设定图时自动回退原图）。
- 商品原图含清晰真人面孔可能触发供应商审核，画面优先安排商品特写、手部、背影或剪影；若审核拒绝源于自动注入的原图人脸，仅改提示词无效，请作者裁剪、更换原图或调整模型配置。

## 工作流程

1. **查缺口与复用** — 调 `mcp__arcreel__get_asset_sheet_status` 核对本集或全项目缺口。描述已改但旧图仍适用时，经作者同意后调 `mcp__arcreel__keep_asset_sheet` 沿用旧图。可跨项目复用的资产先用 `mcp__arcreel__list_global_assets` 与 `mcp__arcreel__apply_global_assets` 从本地全局资产库引入（或用 `mcp__arcreel__save_asset_to_global_library` 保存；本地全局资产库绝不触发第三方供应商上传，供应商素材库操作见[项目运营与素材库](../manage-project/references/project-operations.md#供应商素材库)）。
2. **生成设定图** — 调用 `mcp__arcreel__submit_generation`（`target="asset_sheets"`，省略 `unit_ids` 只补缺图；重画用 `unit_ids=["character/小林","character/小林/雨夜"]` 和 `force=true`；按 `episode_id` 仅补本集引用的缺图资产）。角色造型与基础造型同批生成，基础造型失败时造型会记为依赖受阻。声明了原图却读不到时，请作者在 Web 重新上传或清除原图引用。结果读法见[生成结果解读](../generate-storyboard/references/generation-results.md)。
3. **按需查看**。作者要求核对外观、构图或版本时，用 `mcp__arcreel__inspect_media`，参见[审图细则](references/image-review.md)。要回滚先用 `mcp__arcreel__list_resource_versions` 查版本。

## 编辑 vs 重新生成

- **局部微调**（改发色、去杂物、调光线，构图与整体设计满意）：调用 `mcp__arcreel__submit_generation`，传 `target="image_edits"`、`resource_type` 和 `edits=[{"id":"小林","instruction":"改为黑发"}]`。编辑不改写 `description`，后续按描述重画不会保留局部改动。
- **推翻构图或修改设定**：先用 `mcp__arcreel__upsert_project_assets` 更新 `description`，再调 `mcp__arcreel__submit_generation` 点名重画。

## 角色声音样例（两步确认）

为角色制作参考音频样例必须分两步，绝不自动采用：

1. 调用 `mcp__arcreel__generate_character_voice_sample` 生成候选试听（不写入角色参考音频）。
2. 请作者在 Web 端试听确认后，再调用 `mcp__arcreel__confirm_character_voice_sample` 正式采用；需在视频生成中启用角色参考音频时，经 `mcp__arcreel__patch_project` 将 `character_voice_binding` 设为 `"reference_audio"`。

## 质量检查

- **角色**：三视图面部、发型、服装与配饰一致，无肢体或五官崩坏。
- **场景**：构图与标志特征清晰，光线氛围贴合设定。
- **道具**：主体清晰，材质与细节准确。
- **商品**：品牌文字、配色、材质、比例与原图一致，不出现多余手部或模特。
