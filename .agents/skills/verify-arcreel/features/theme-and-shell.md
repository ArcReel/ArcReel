# 主题与外壳

用户可以在设置的「外观」分区切换「浅色 / 深色 / 跟随系统」主题。偏好保存在本机，刷新后仍然生效。项目工作区由左侧栏、画布和 Agent 面板组成。窗口宽度小于 1280px（`80rem`）时，侧栏自动折叠为 56px 宽的图标轨，用户可以临时展开。

## Sub-features

- `theme-switch`：主题单选组选择「深色」或「浅色」后立即切换 `<html>.dark` 类。
- `theme-persist`：刷新后 `localStorage.arcreel_theme` 与 `.dark` 类保持不变。
- `sidebar-compact`：在 `<1280` 宽度下，概览路由的侧栏为折叠态，显示「展开侧栏」按钮。
- `sidebar-expand`：点击「展开侧栏」后出现「折叠侧栏」按钮，「项目概览」导航与「添加一集」可以点击。
- `sidebar-desktop`：在 `≥1280` 宽度下，概览路由的侧栏默认展开。

## How to get to it (user POV)

- 主题：访问 `/app/settings?section=appearance`，在「主题」单选组中选择。
- 侧栏：在项目概览页使用侧栏底部的「折叠侧栏」或「展开侧栏」按钮。

## Driving it with Playwright

Preconditions:

- 主题检查：浏览器的 `colorScheme` 与目标主题相反，从而证明是用户偏好覆盖了系统设置。不要预先写入 `localStorage`。
- 侧栏检查：已有种子项目；新上下文中没有记住的侧栏偏好。

- **切换主题。** 在 `radiogroup「主题」` 中点击 `radio「深色」` 或 `radio「浅色」`。`.dark` 类立即切换。
- **主题持久化。** `page.reload()` 后，`localStorage.arcreel_theme` 等于目标主题，`.dark` 类不变。
- **窄窗折叠（1024×768）。** 访问概览路由，`button「展开侧栏」` 可见。
- **窄窗展开。** 点击「展开侧栏」，等待 `button「折叠侧栏」` 出现。「项目概览」导航与「添加一集」通过命中测试，点击「添加一集」后出现 `menuitem「新建一集」`。整个过程中文档没有横向溢出。
- **桌面展开。** 在矩阵的每个桌面档中，概览路由不出现「展开侧栏」。

## Gotchas

- 窄窗探针只判断可操作性，不判断视觉美观。美观判断以 4 个桌面档为准。
- 侧栏折叠偏好保存在 `localStorage.arcreel_workspace_sidebar_collapsed`。手工复验时如果用户曾经折叠过侧栏，桌面档也会显示为折叠态，应使用新的上下文。
- 在折叠态下，分集路由显示的「展开侧栏」是路由触发的临时折叠，不能证明断点生效。
