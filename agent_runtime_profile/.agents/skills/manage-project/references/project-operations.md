# 项目运营、回收站与素材库

## 文本读取与项目文件

- 列出或只读查看项目业务文本文件（`project.json`、`source/`、`scripts/`）可用 `mcp__arcreel__list_project_files` 与 `mcp__arcreel__read_project_file`；修改正式脚本或本集原文必须走各自专用读写工具，以严格校验修订号。
- 删除未引用文件或非当前历史版本用 `mcp__arcreel__delete_project_file`（移入项目回收站）。

## 找回对象

- `delete_asset`、`delete_timeline`、`delete_project_file`、`manage_episode(action="delete")`、`patch_episode_script` 的 `remove`、`redo_script` 与 `merge_asset` 删除的内容均移入项目回收站，不彻底删除。
- 恢复前先用 `mcp__arcreel__list_trash_records` 确认 `record_id`，再调 `mcp__arcreel__restore_trash_record`。恢复只新增不覆盖（加回的镜头分配新镜号，重名自动换名）；若返回 `degraded=true`，告知作者已恢复内容并引导其在 Web「项目设置 → 文件与备份」下载 `download_only` 结构文件。
- **项目内的文件**可在 Web「项目设置 → 文件与备份」中找回，项目备份也在这里导出。清空回收站和彻底删除仅限作者自行操作。
- **整个项目**由作者在 Web「全局设置 → 通用 → 已删除项目」中找回。
- **升级保留的副本**按项目顶栏「升级报告」或导入 ZIP 时预览的路径查找。路径相对于项目目录。报告确认后，管理员仍可查阅项目目录下的 `.migration_report.json`，将副本复制到项目外核对。

## 本地全局资产库 vs 供应商素材库

两者严格隔离，绝不混淆：

### 本地全局资产库（仅本地跨项目复用）

- `mcp__arcreel__list_global_assets`：检索本地全局资产库。
- `mcp__arcreel__apply_global_assets`：按 `skip` / `overwrite` / `rename` 冲突策略将全局资产（含设定图、角色造型与角色参考音频）应用到当前项目。
- `mcp__arcreel__save_asset_to_global_library`：将当前项目资产保存到本地全局资产库，绝不上传至任何第三方供应商素材库。

### 供应商素材库

- 查询入库关联与远端素材用 `mcp__arcreel__query_provider_assets`（`view="links"` / `"library"`）；导入远端素材为本地新版本并关联用 `mcp__arcreel__select_provider_library_asset`；解除关联用 `mcp__arcreel__release_provider_asset_link`（两侧图片均保留）。
- 入库用 `mcp__arcreel__upload_to_provider_asset_library`（会把图片发送到第三方素材库，解除关联后远端仍保留）；复查处理中关联用 `mcp__arcreel__recheck_provider_asset_link`。
- 收到供应商审核拒绝或素材库异常码（如 `provider_input_image_rejected*`、`provider_input_asset_rejected*`、`provider_input_frame_rejected`、`provider_asset_link_processing`、`provider_asset_link_failed`）时，如实说明原因与可选处理路径（入库、换图、解绑重传或等待），由作者决定后续动作；上传素材与付费重生成是两次独立操作，禁止自动解绑、重传或重生成。
- 对象存储连接与供应商素材库账号绑定在 Web 设置页配置；远端素材改名或删除在供应商控制台完成。
