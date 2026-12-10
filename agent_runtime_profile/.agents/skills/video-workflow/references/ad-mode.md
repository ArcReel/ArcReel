# 广告/短片模式差异

广告/短片项目（`content_mode="ad"`）只有一集，正式剧本固定为 `scripts/episode_1.json`，按 `target_duration` 规划镜头，跳过源文上传、分集规划与脚本规划确认，也不开放多宫格装配。其余计划查询、生成结果、审图、视频准入与剪辑流程与主工作流一致。

## `collect_project_input` / `draft_selling_points`：创作输入

- **带货推广片**：若缺少商品原图，引导用户在 Web 端添加商品并上传原图；商品描述、品牌、卖点与 `brief`（创作灵感）均可经 `mcp__arcreel__patch_project` 写入。
- **品牌或独立短片**：将主题、情绪、画风与节奏写进 `brief` 即可，无需询问商品，也不套用带货结构；角色、场景、道具照常可用。
- `status.content.products_without_selling_points` 非空时，可主动提出按创作诉求、商品描述与原图起草卖点，经用户确认后用 `mcp__arcreel__patch_project` 写回；没有卖点也允许直接生成剧本。

## `generate_script`：直接生成正式脚本

有 `brief` 或商品后，调用 `mcp__arcreel__generate_episode_script({"episode_id": target.episode})` 直接产出正式脚本（分镜图生视频为 `shots[]`，参考生视频为 `video_units[]`），同时按回执登记新引用资产。向用户展示镜头与口播内容；总时长明显偏离 `target_duration` 时主动提示。整份重做走 [generate-script](../../generate-script/SKILL.md) 的 `regenerate: true` 确认流程；局部改动用 `mcp__arcreel__patch_episode_script`。

## 商品保真检查（分镜图 / 参考生视频前）

1. 生成分镜图前（或参考生视频首次生成视频前），若商品已有 `product_sheet`，请用户在商品资产页确认其与原图一致；不一致时按用户要求重做或局部编辑。仅有商品原图时可直接继续。
2. 分镜图生视频按 `products_in_shot` 自动注入商品参考（有资产图时同时带资产图与原图），提示词用 `@[商品名]` 指认即可，无需重复描述外观；视频阶段沿用分镜图，不重复注入商品参考；氛围镜头仅用项目风格。
3. 参考生视频按正文 `@[名称]` 首次出现顺序装配参考图（商品缺资产图时自动回退原图；角色、场景、道具缺图时先补资产图）。
4. 商品原图含清晰真人面孔时，提前提示可能触发供应商审核，规划画面优先采用商品特写、手部、背影或剪影。若审核拒绝源于自动注入的原图人脸，仅改提示词构图无法消除，应引导用户裁剪或更换原图、或按意愿调整项目模型配置。
