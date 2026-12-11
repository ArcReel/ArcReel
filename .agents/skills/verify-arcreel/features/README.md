# ArcReel 核验特性地图

本目录是 ArcReel 创作者主路径的核验来源。驱动实例前先读本索引，再按对应特性文件执行。`scripts/drive.mjs` 按本地图实现种子与矩阵走查；本地图与脚本选择器保持一致，修改任一方时同步另一方。

## 基线前置条件

- 用 `instance.py launch` 启动隔离实例，`instance.py doctor` 全部检查通过。
- 新数据根中没有项目，引导状态为未看过，也没有配置任何供应商。
- 浏览器上下文使用 `locale: zh-CN`、`reducedMotion: reduce` 和 `deviceScaleFactor: 1`。选择器按简体中文无障碍名称编写。
- 只驱动本次 launch 启动的实例。

## 驱动约定

- 优先使用 ARIA 角色与无障碍名称，其次使用 `data-slot` / `data-onboarding`。不要依赖坐标、DOM 顺序或 Tailwind 类名。
- 等待具体 locator 或响应出现，不使用固定时长的 sleep。
- 主题由 `localStorage.arcreel_theme`（`light` / `dark` / `system`）决定，并以 `<html>` 上的 `.dark` 类生效。矩阵走查在加载前写入该值，并断言 `.dark` 类与主题一致。

## 证据与跳过

- 每一步都记录用户操作和操作后的状态截图；写入操作还要在刷新或新会话中回读，并核对 `data_dir/data/projects/` 下的落盘文件。
- 前置条件无法满足的入口，记录尝试的路线和缺失的前置条件。不要把其他路径上的通过结果算作该入口已验证。

## 特性

- [大厅与首次引导](./lobby-onboarding.md)：项目大厅、首次引导的跳过、项目卡片回读。
- [新建项目](./create-project.md)：两步向导、必填项提示、创建后进入项目概览。
- [分集](./episodes.md)：「添加一集」菜单、新建一集弹窗、分集页的脚本规划空态、刷新回读。
- [主题与外壳](./theme-and-shell.md)：设置页的主题切换与持久化，以及 `<1280` 侧栏自动折叠与展开。
