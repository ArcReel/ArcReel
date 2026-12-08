# 新建项目

新建项目向导分两步：「作品设定」填写标题、创作类型、画面比例和生成方式；「风格与节奏」选择画风、目标时长与模型。点「创建项目」后进入新项目的概览页。

## Sub-features

- `wizard-required`：第一步未填写时禁用「下一步」，并在底栏提示「还需要：项目标题、创作类型、生成方式」。
- `wizard-create`：填写必填项，经过两步后创建项目，跳转到 `/app/projects/<项目名>`。
- `wizard-cancel`：「取消」关闭向导，不创建项目。

## How to get to it (user POV)

- 点击大厅顶栏或空态中的「新建项目」。

## Driving it with Playwright

Preconditions:

- 已关闭首次引导。没有配置供应商也能建项，模型保持「跟随全局默认」。

- **打开向导。** 点击「新建项目」。出现 `getByRole("dialog", { name: "新建项目" })`，`textbox「项目标题」` 获得初始焦点（`toBeFocused()`，未通过记为 `wizard_initial_focus` 发现项）。
- **填写必填项。** 填写 `textbox「项目标题」`，点击 `radio /旁白\/解说/` 与 `radio /分镜图生视频/` 所在的 `<label>` 卡片（`radio.locator("xpath=ancestor::label[1]")`），并断言两个 radio 均为 `toBeChecked()`。之后「下一步」可用。
- **创建。** 依次点击「下一步」和「创建项目」，等待 URL 匹配 `/app/projects/[^/]+$`。概览页出现与标题同名的 heading，`data_dir/data/projects/<项目名>/project.json` 中包含该标题。
- **取消。** 在矩阵走查中打开向导后点击「取消」，dialog 隐藏，仍停留在 `/app/projects`，且项目卡片数（`list「项目」` 下的 `listitem`）与 `data_dir/data/projects/` 下的项目目录数都与打开前相同；否则记为 `wizard_cancel_changed_projects`。
- **矩阵首屏。** dialog 整体位于视口内，主 CTA 为 dialog 内的「下一步」。未填写时该按钮处于禁用态，但须可见且不被遮挡。

## Gotchas

- 对 radio 调用 `check({ force: true })` 可能不会改变 React 状态。应点击 radio 所在的 `<label>` 卡片，再断言 checked。
- 第二步的「创建项目」会立即发请求；没有供应商时风格与模型使用默认值，仍可创建成功。
- 项目名（URL 段）由服务端根据标题生成，例如 `12-08t13-41-005430e4`。取 URL 的最后一段，不要自行拼接。
