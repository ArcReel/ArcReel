# 创作者旅程测试

按创作步骤查找现有用例。P0 覆盖写稿、生成、交付与数据安全，P1 覆盖供应商、对象存储和移动端。运行命令见[运行测试](testing.md)。

## P0 创作与交付

| 旅程 | 现有验证 | 待覆盖的接缝 |
| --- | --- | --- |
| 整本原文 → 分集 → 镜头草稿 → 保存 | [原文实机](../../frontend/e2e/live/episode-manuscript.spec.ts) 分别验证选段分集、保留出处及后续进度，以及从本集原文选段建镜、冲突后保存和刷新回读。 | 导入整本原文再建镜由两条实机用例分段验证。 |
| 资产任务 → 确认保存 → 可用素材 | [资产实机](../../frontend/e2e/live/asset-tasks.spec.ts) 提交配音参考样本任务，验证样本在离开最近任务页后仍可确认，回读角色的参考音频路径。[样本路由集成](../../tests/integration/server/routers/generation/test_generate_router_voice_sample.py) 核对正式音频内容与旧文件清理。[设定图提交集成](../../tests/integration/server/services/tasks/test_formal_image_commit.py) 核对生成基准和登记失败时的回滚。 | 浏览器中生成设定图并读取新图，以及保存参考音频后在其他创作步骤使用它。 |
| 取件失败 → 接续下载 → 保持原任务和账单 | [下载恢复集成](../../tests/integration/server/agent_toolset/test_retry_task_download_and_contracts.py) 让真实 worker 走续传执行器，核对供应商任务 ID、任务行和用量记录，捕获任何重新提交。[任务路由集成](../../tests/integration/server/routers/generation/test_tasks_router.py) 验证 HTTP 准入。[任务中心组件测试](../../frontend/src/components/studio/shared/TaskCenterPopover.test.tsx) 核对重试时提交原任务 ID。 | 浏览器点击「重试下载」后回到生成结果。 |
| 分镜图 → 视频 → 时间线 | [视频任务集成](../../tests/integration/server/services/tasks/test_execute_video_task.py) 验证 worker 提交当前分镜参考，并记录已受理请求的快照。[视频落盘集成](../../tests/integration/lib/artifacts/test_video_artifact_commit.py) 核对正式视频选择与登记。[成片实机](../../frontend/e2e/live/final-cut.spec.ts) 从已上传的视频开始，在剪辑视图按脚本建立时间线。 | 浏览器发起分镜图生视频，生成结果进入时间线。 |
| 剪辑 → 导出成片 → 可播放文件 | [成片实机](../../frontend/e2e/live/final-cut.spec.ts) 保存片段定格，提交真实渲染任务，通过浏览器下载 MP4，解码并核对时长包含本次定格。[成片集成](../../tests/integration/server/services/presentation/test_timeline_final_cut.py) 检查字幕、音频和产物时效。 | — |
| 剪映草稿 → 写入本机草稿目录 | [桌面本地](../../desktop/e2e/desktop-integration.spec.ts) 和 [桌面远端](../../desktop/e2e/desktop-remote.spec.ts) 使用[同一套安装断言](../../desktop/e2e/draft.ts)，验证导出、安装目录和草稿文件。[草稿集成](../../tests/integration/server/services/presentation/test_timeline_jianying_draft.py) 核对剪映版本、轨道和本机路径。 | 在剪映应用中打开并播放草稿。 |
| 归档导出与导入 → 回收站恢复 | [归档与回收站实机](../../frontend/e2e/live/archive-and-trash.spec.ts) 验证 ZIP 内容、重名导入、项目资产和项目恢复，恢复后回读设定图字节。[时间线路由集成](../../tests/integration/server/routers/projects/test_edit_timeline_management_router.py) 验证时间线及成片一同恢复。 | 浏览器中打开恢复的时间线并下载原成片。 |
| 并发修改 → 保留草稿 → 核对修订并重做 | [原文实机](../../frontend/e2e/live/episode-manuscript.spec.ts) 和[剪辑冲突实机](../../frontend/e2e/live/edit-stage-conflict.spec.ts) 分别验证脚本与时间线的写入冲突。剪辑用例还覆盖 SSE 刷新、读回失败时阻止导出、重试读回和仅一次重做。 | — |
| 重启 → 会话或生成任务恢复 | [桌面启动实机](../../desktop/e2e/desktop-core.spec.ts) 验证重启后浏览器存储仍属于同一个应用源。[任务恢复集成](../../tests/integration/lib/generation/test_restart_recovery.py) 验证停止时保留可恢复任务、下载重试和用量记录的恢复。 | 浏览器在后端重启后观察同一个供应商任务继续执行并使用结果。 |
| 登录 → 授权访问 → 隔离 | [认证实机](../../frontend/e2e/live/auth.spec.ts) 验证真实登录、匿名访问拒绝和会话失效后重回登录页。[桌面远端实机](../../desktop/e2e/desktop-remote.spec.ts) 验证同源远端账号的浏览器存储隔离。[权限集成](../../tests/integration/server/http/test_auth_enforcement.py) 验证下载凭证仅适用于选定文件。[运行时集成](../../tests/integration/test_runtime_lifecycle_isolation.py) 验证不同数据根的读写隔离。 | 认证实机使用一个账号，桌面账号隔离场景验证客户端存储。 |

## P1 配置与设备

| 旅程 | 现有验证 | 待覆盖的接缝 |
| --- | --- | --- |
| 自定义供应商与调用端点 | [供应商和端点实机](../../frontend/e2e/live/custom-providers-and-endpoints.spec.ts) 验证配置持久化、连通性探测、模型发现和本地 HTTP 替身上的端点试跑。 | 用保存的自定义配置提交项目内的正式生成任务。 |
| 对象存储配置与切换 | [对象存储实机](../../frontend/e2e/live/object-storage.spec.ts) 验证五步测试、目标切换、清理和刷新回读。[存储收敛集成](../../tests/integration/server/routers/system/test_object_storage_convergence.py) 验证项目与全局素材在不同存储目标间迁移，以及中断后恢复。 | 浏览器切换存储目标后使用已有创作素材。 |
| 移动端创作 | [手机实机](../../frontend/e2e/live/mobile-smoke.spec.ts) 验证脚本、分镜和剪辑可达，抽屉互斥，以及上传后从通知返回剪辑。 | 手机端从剪辑视图完成下载。 |

补测时优先用一条实机用例穿过缺失的界面或下载接缝。生成准入、计费、权限与异常恢复继续由对应的集成测试覆盖。成片实机通过生产上传入口准备一段一秒的合成画面，因此能用真实渲染和下载验证剪辑改动，且无需外部供应商或账号。
