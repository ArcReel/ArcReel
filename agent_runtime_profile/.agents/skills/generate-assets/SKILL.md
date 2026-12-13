---
name: generate-assets
description: 为项目的角色、场景、道具、商品及角色造型生成或整理设定图，涵盖状态查询、提示词预览、版本回滚、造型管理、本地全局资产库复用与审图检查点。当用户要求生成、重画、编辑或沿用设定图、管理角色造型或跨项目复用本地全局资产时使用。
---

# 生成与管理设定图

为角色、场景、道具、商品及角色造型创建并维护设定图，保证跨镜头视觉一致性。图像供应商由项目设置决定，提示词写法见[内容与生成模式参考](../video-workflow/references/generation-modes.md#提示词写法)。

## 共同约定

- 所有资产 `description` 使用连贯的**叙事式段落**，不堆砌关键词列表。最终送进图像模型的完整提示词（布局、防崩与反向提示词）由服务端统一拼装；付费生图前可用 `mcp__arcreel__get_prompt_preview` 核对逐字提示词。
- 补缺只处理 `missing`。描述已改时，先对照现有设定图和新描述。用户决定沿用旧图时，用 `mcp__arcreel__keep_asset_sheet` 认可这次描述变更。画风、参考图等其他变化仍需单独核对。
- 角色衍生（`本体/衍生`）与本体同批生成：本体图成功后才提交衍生，本体失败则衍生报 `generation_dependency_failed`。

## 各类资产编写与输出布局

| 类型 | `description` 重点 | 输出布局 |
| --- | --- | --- |
| **角色（`character`）** | 年龄、体态、五官、发型、服饰与气质；衍生只写相对本体的变化（编辑指令口吻） | 横版 16:9 纯白背景三视图（正面 / 90° 侧视 / 背面水平排列），三面板一致 |
| **场景（`scene`）** | 空间形态、光线、氛围与可跨镜头识别的标志特征 | 横版 16:9 单张环境全景建立镜头 |
| **道具（`prop`）** | 尺寸、材质、纹样与辨识细节 | 横版 16:9 纯净浅灰背景单张道具图 |
| **商品（`product`）** | 外观、品牌文字、配色、材质、比例与结构 | 横版 16:9 纯净浅灰背景、均匀棚拍布光单张商品图 |

## 工具调用

| 操作 | 工具 |
| --- | --- |
| 查全项目 / 某类 / 本集资产图状态 | `mcp__arcreel__get_asset_sheet_status({"type": "character", "only_pending": true})`（可省略 `type` / `only_pending`，或传 `episode_id` 限单集） |
| 付费生图前预览完整提示词 | `mcp__arcreel__get_prompt_preview({"target_type": "character", "target_id": "张三"})`（支持 `character` / `scene` / `prop` / `product` / `character_derivative`，衍生 `target_id` 为 `角色名/衍生名`，可带 `description` 草稿预览） |
| 生成本集引用的全部缺图资产 | `mcp__arcreel__generate_assets({"episode_id": 3})`（不与 `type` / `names` 同用） |
| 生成全项目 / 某类 / 指定资产图 | `mcp__arcreel__generate_assets({"type": "character", "names": ["张三", "张三/战损"]})`（省略 `names` 补缺） |
| 列出 / 重命名角色衍生 | `mcp__arcreel__list_character_derivatives`、`mcp__arcreel__rename_character_derivative` |
| 删除资产或角色衍生（进回收站） | `mcp__arcreel__delete_asset`（先传 `dry_run: true` 预览按集引用影响，获确认后执行） |
| 查看与回滚历史版本 | `mcp__arcreel__list_resource_versions`、`mcp__arcreel__restore_resource_version`（支持 `character` / `scene` / `prop` / `product` / `character_derivative`） |
| 本地全局资产库跨项目复用 | `mcp__arcreel__list_global_assets`、`mcp__arcreel__apply_global_assets`（`skip` / `overwrite` / `rename`）、`mcp__arcreel__save_asset_to_global_library` |

**本地全局资产库与供应商素材库严格隔离**：`list_global_assets` / `apply_global_assets` / `save_asset_to_global_library` 仅做本地跨项目复用，绝不触发任何供应商素材库上传。需要操作第三方供应商素材库时，按[项目数据与运营操作](../video-workflow/references/project-operations.md#供应商素材库)使用独立工具。上传会把图片发送到指定账号的第三方素材库。

生成结果按 `requested / succeeded / failed / blocked / skipped` 逐 ID 返回（如 `character/张三`、`character/张三/战损`），按每项 `problem.code` 与 `problem.action` 处理，详见[生成结果契约](../video-workflow/references/generation-results.md)。

## 工作流程

1. **查缺口与预检** — 调 `mcp__arcreel__get_asset_sheet_status` 确认缺失项，必要时用 `mcp__arcreel__get_prompt_preview` 核对最终提示词；也可先从本地全局资产库复用已有资产（`list_global_assets` + `apply_global_assets`）。
2. **入队生成** — 调用 `mcp__arcreel__generate_assets`。声明了原图却读不到时返回 `asset_original_missing`，请用户在 Web 重新上传原图或清掉原图引用。
3. **审核检查点** — 按「审核检查点：审图」审阅生成成功的资产图，把报告与处理建议交给用户确认后再决定批准、编辑、重新生成或回滚历史版本。

## 审核检查点：审图

资产图生成完成后，先看图再交用户确认。审图只读不产生生成费用；详见[审图细则](references/image-review.md)。

1. **审阅**：内嵌宿主由主 Agent 为本轮生成成功的资产按同类型、每组至多 20 张并行调用 `delegate_task(role="review")` 派发只读审图子会话（附[审图细则](references/image-review.md)、写明 `character` / `scene` / `prop` / `product` / `character_derivative`、资产名及用户关注点）；外部 MCP 宿主直接按[审图细则](references/image-review.md)调用 `mcp__arcreel__inspect_images` 完成审阅。
2. **交给用户**：汇总各组结论（可用、建议编辑/重做及原因、存疑）。存在问题或存疑项时，请用户确认要处理的资产及处理方式（内嵌宿主用 `AskUserQuestion` 的 `multiSelect: true` 一次勾选）。用户确认前不重新生成，也不编辑。
3. **执行**：按用户勾选走下节「编辑 vs 重新生成」或回滚旧版，完成后可对新版本再审一次验收。

用户追问某几张资产图时，直接用 `mcp__arcreel__inspect_images` 看图回答，不必派发子智能体。

## 审核检查点：编辑 vs 重新生成

- **局部微调**（改发色、去杂物、调光线，构图与整体设计满意）→ `mcp__arcreel__edit_images({"resource_type": "character", "edits": [{"id": "张三", "instruction": "把头发改成红色"}]})`。编辑不会更新 `description`，后续若按 `description` 重生会丢掉局部改动（可经 `restore_resource_version` 找回）。
- **推翻构图或修改设定** → 先经 `mcp__arcreel__patch_project` 更新 `description`，再调 `mcp__arcreel__generate_assets` 重画整图。

## 质量检查

- **角色**：三视图（正面 / 侧视 / 背面）面部、发型、服装与配饰一致，无畸形崩坏。
- **场景**：构图与标志特征突出，光线氛围贴合设定。
- **道具**：主体清晰，质感与细节准确。
- **商品**：与原图品牌文字、配色、材质、比例与结构一致，不出现手部、模特及其他出镜人物。
