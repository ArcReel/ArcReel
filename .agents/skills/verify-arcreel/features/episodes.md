# 分集

用户在项目侧栏的「分集」区新建一集，填写标题和本集原文后进入分集页。分集页的「脚本规划」标签提供「交给 Agent」「AI 规划」「从空白开始」三个入口，并在下方展示本集原文。

## Sub-features

- `episode-menu`：侧栏「添加一集」按钮展开菜单，含「新建一集」「上传集原文」两项。
- `episode-create`：在「新建一集」弹窗中填写标题、集原文，点「新建」后跳转到 `/app/projects/<项目名>/episodes/1`。
- `episode-empty-plan`：分集页显示「这一集还没有脚本」以及三个规划入口。
- `episode-persist`：刷新后标题与原文仍在；原文落盘到 `projects/<项目名>/source/episode_1.txt`。

## How to get to it (user POV)

- 打开项目概览，点击侧栏「分集」右侧的「添加一集」。
- 打开已有分集：点击侧栏中的分集条目，或访问 `/app/projects/<项目名>/episodes/<序号>`。

## Driving it with Playwright

Preconditions:

- 已按 [新建项目](./create-project.md) 创建项目，当前位于概览页。

- **打开弹窗。** 点击 `button「添加一集」`，再点击 `menuitem「新建一集」`，出现 `getByRole("dialog", { name: "新建一集" })`。
- **填写并新建。** 填写 `textbox「标题」` 与 `textbox /集原文/`，点击 `button「新建」`，等待 URL 以 `/episodes/1` 结尾，并且页面上出现原文文本。
- **回读。** `page.reload()` 后标题仍可见，`textbox「本集原文」` 的值仍等于原文；`data_dir/data/projects/<项目名>/source/episode_1.txt` 的内容（去首尾空白）等于原文。
- **矩阵首屏。** 概览页主画面为「故事设定」中的 `textbox「梗概」`，主 CTA 为「添加一集」。展开菜单后，主画面为 `menu`，主 CTA 为 `menuitem「新建一集」`，按 Escape 关闭。分集页主画面为 `textbox「本集原文」`，主 CTA 为 `button「AI 规划」`。

## Gotchas

- 分集路由在任何宽度下都会自动折叠侧栏。核验侧栏断点要回到概览路由，见 [主题与外壳](./theme-and-shell.md)。
- 没有供应商时，「AI 规划」「交给 Agent」点击后会失败。矩阵只验证它们在首屏内可点击，不会触发真实生成。真实生成归 [部署冒烟](../references/deployed-smoke.md)。
- 没有视频供应商时，概览和分集页会请求 `GET /api/v1/projects/<项目名>/video-capabilities` 并得到 422。这是无供应商实例的已知基线，会作为 `network_or_console` 发现项出现。
