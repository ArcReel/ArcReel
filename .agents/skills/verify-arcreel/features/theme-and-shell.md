# 主题与外壳

打开 `/app/settings?section=appearance`，在「主题」单选组中依次选择浅色和深色。每次刷新后核对 `localStorage.arcreel_theme` 与 `html.dark`。矩阵独立注入各主题，避免上个视口的偏好影响本次检查。

在 1280px 以上（含）打开首集脚本，核对侧栏展开。1024×768 下从大厅卡片进入，确认 `studio-shell` 使用 `drawers`。切到「分镜」，收起侧栏并核对 `data-sidebar=rail`，点击「展开侧栏」，检查「收起侧栏」和「打开检查器」的中心命中。打开检查器后按 Escape 关闭，再用「新会话」打开 Agent 抽屉并按 Escape 关闭。大厅与工作台都不能出现页面级横向滚动。
