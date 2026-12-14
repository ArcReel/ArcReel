# 项目数据与运营操作

## 编辑项目、分集与正式脚本

- **项目设置与资产**：统一经 `mcp__arcreel__patch_project`（`settings` / `table`+`entries` / `overview` 三选一）写入，涵盖画风、比例、默认/目标时长、多宫格开关、有声视频、项目级各媒体模型与推理强度、TTS 配音配置、资产定义与项目概述；禁止直接编辑 `project.json`。
- **分集生命周期**：新建集、调整播出顺序、建空白正式脚本、删除集（移入回收站）均使用 `mcp__arcreel__manage_episode`。`action="delete"` 须先省略 `revision` 预览并向用户展示 `impact.text`，获确认后再带 `impact.revision` 提交（有活跃任务时会被拒绝）。改集标题用 `mcp__arcreel__patch_episode_meta`。
- **编辑正式脚本**：先 `mcp__arcreel__get_episode_script` 取正文与 `revision`，再用一次 `mcp__arcreel__patch_episode_script` 传入 `base_revision` 与有序 `operations[]`（`update` / `insert` / `move` / `remove` / `split`）原子提交。revision 冲突时重读最新内容后重算操作。修改 `image_prompt` 或 `video_prompt` 后，已有付费产物仍可用，由用户决定是否重生成。

## 编辑源文

- 广告项目已有第 1 集。先用 `mcp__arcreel__get_episode_source` 读取 `episode_id=1`，再用 `mcp__arcreel__edit_source_text` 把简报写入该集的 `text`，带上读到的 `source.revision`。
- 其他项目导入原文用 `mcp__arcreel__upload_source`。整本选 `role="whole_source"`，已拆好的单集逐集用 `role="episode"`。按原稿选择 `source_kind`（小说 `novel`、剧本 `screenplay`），与项目创作类型无关。首次导入会尝试调用文本模型生成故事设定。若返回 `overview_error`，原文已经保存。
- 写稿、修改或核对摘录时用 `mcp__arcreel__get_episode_source` 读取 `episode_id` 对应的本集原文。把读到的 `source.revision` 传给 `mcp__arcreel__edit_source_text` 的 `revision`。整段改写传 `text`，局部修改传 `replacements`，按顺序用 `new_text` 替换唯一命中的 `old_text`。只改类型时传 `source_kind`。
- 遇到冲突先保留拟稿，重读本集并核对差异，确认仍适用的改动再提交。正式脚本使用独立的脚本修订号。

## 全媒体历史版本与回滚

- `mcp__arcreel__list_resource_versions` 与 `mcp__arcreel__restore_resource_version` 统一覆盖全部 9 类版本化资源：`video`、`character`、`scene`、`prop`、`product`、`character_derivative`、`storyboard`、`grid`、`narration_audio`。
- 版本恢复切换 `current` 指向并同步维护产物清单与派生状态（例如恢复 `grid` 会复位 `split_at`），不收费、不重生成；存在在途占用任务或缺少完整还原依据时会返回结构化错误。

## 任务排障、接续取件与费用查询

- **活跃任务**：用 `mcp__arcreel__list_active_tasks` 查看当前项目排队与运行中任务快照（含文本流进度与集/分镜位置）。
- **取消排队任务**：取消整批用 `mcp__arcreel__cancel_generation_batch`，取消单个排队任务用 `mcp__arcreel__cancel_task(task_id=...)`（仅限归属当前项目的排队任务，运行中任务不可取消，严禁猜测或跨项目传 `task_id`）。
- **接续失败下载**：遇到 `artifact_download_failed` / `retry_artifact_download` 时，调用 `mcp__arcreel__retry_task_download(task_id=...)` 原地接续取件，绝不新建付费生成任务。
- **项目费用**：生成前用 `mcp__arcreel__estimate_generation` 查可执行目标和估算金额。用 `mcp__arcreel__get_project_cost` 查已结束的调用汇总，传 `view="usage"` 分页查明细。

## 回收站

1. 删除项目资产或角色衍生用 `mcp__arcreel__delete_asset`（建议先 `dry_run=true` 预览按集引用影响）；删除剪辑时间线用 `mcp__arcreel__delete_timeline(timeline=...)`；删除未引用文件或非当前历史版本用 `mcp__arcreel__delete_project_file`。上述删除一律移入项目回收站（默认保留 30 天），不彻底删除。
2. `patch_episode_script` 的 `remove`、正式脚本覆盖及 `merge_asset`均会写入删除记录。
3. 恢复前用 `mcp__arcreel__list_trash_records` 确认记录 ID，再调 `mcp__arcreel__restore_trash_record`。恢复只新增不覆盖（分镜/单元分配新 ID、重名自动换名）；若返回 `degraded=true`，告知用户已恢复内容并引导其在 Web「项目设置 → 文件与备份」下载 `download_only` 结构文件。
4. 清空回收站与彻底删除仅限用户在 Web「项目设置 → 文件与备份」操作，Agent 永不代执行。

## 本地全局资产库 vs 供应商素材库

两者严格隔离，**绝不混淆**：

### 本地全局资产库（跨项目复用，不触发第三方上传）

- `mcp__arcreel__list_global_assets`：浏览/检索本地全局资产库（无项目作用域）。
- `mcp__arcreel__apply_global_assets`：将全局资产（含资产图、衍生图与角色参考音频）按 `skip` / `overwrite` / `rename` 冲突策略应用到当前项目。
- `mcp__arcreel__save_asset_to_global_library`：将当前项目资产保存到本地全局资产库。此操作严格仅存本地，绝不上传或提交至任何供应商素材库。

### 供应商素材库

- `mcp__arcreel__query_provider_assets(view="links")` 查图片当前版本的入库关联、可用账号与外部 URL 供给状态；`view="library"` 浏览指定账号下的远端素材。
- 用 `mcp__arcreel__select_provider_library_asset` 导入为本地新版本并建立关联；用 `mcp__arcreel__release_provider_asset_link` 解除关联（两侧图片均保留）。
- 入库用 `mcp__arcreel__upload_to_provider_asset_library`，指定图片与账号。此编辑会把图片发送到第三方素材库，解除关联后远端图片仍会保留。要立即复查处理中的关联，调用 `mcp__arcreel__recheck_provider_asset_link(link_id=...)`。
- 收到 `provider_input_image_rejected` 或 `provider_input_image_rejected_at` 时，说明原因和可选的入库方案。上传素材与付费重生成是两次独立操作。
- 收到 `provider_input_asset_rejected` 或 `provider_input_asset_rejected_at` 时，提示在供应商控制台检查已关联的素材，或解除关联后换图。
- 收到 `provider_input_frame_rejected` 时，提示更换或调整首尾帧图片；收到 `provider_input_image_rejected_plain` 时，提示更换或调整输入图片。
- 收到 `provider_asset_link_processing` 或 `provider_asset_link_failed` 时，如实汇报状态或失败原因，由用户决定继续等待、解绑重传或改发普通图片，禁止自动解绑、重传或重生成。
- 对象存储连接、供应商素材库账号绑定在 Web 设置页配置；远端素材改名/删除在供应商控制台完成。
