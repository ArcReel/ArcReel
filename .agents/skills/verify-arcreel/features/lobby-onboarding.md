# 大厅与首次引导

项目大厅（`/app/projects`）列出用户的全部项目，并提供新建和导入入口。用户第一次进入时，系统会弹出 12 步产品引导，引导期间大厅会显示只读的示例项目。

## Sub-features

- `lobby-empty`：无项目时显示「还没有项目」空态，并提供「新建项目」「导入 ZIP」。
- `onboarding-skip`：首次进入弹出引导浮层，「跳过」后浮层关闭，示例项目消失，后续会话不再弹出。
- `lobby-card`：已有项目显示为卡片，可按状态筛选。

## How to get to it (user POV)

- 打开实例根地址，或点击工作区左上角的「项目」。
- 在设置的「通用」分区中可以重新播放引导。

## Driving it with Playwright

Preconditions:

- 新数据根，`GET /api/v1/onboarding/status` 返回 `seen: false`。

- **打开大厅。** 访问 `/app/projects`，同时等待 `GET /api/v1/onboarding/status` 的响应。顶栏按钮出现：`getByRole("button", { name: "新建项目" })` 与 `[data-onboarding="lobby-create-project"]` 的交集。
- **度量引导浮层。** 当 `seen: false` 时，等待 `.driver-popover` 内的「下一步」出现，截图并度量浮层（种子阶段的 `onboarding` 屏）。
- **跳过引导。** 点击 `.driver-popover` 内的 `getByRole("button", { name: "跳过" })`。浮层隐藏后，「新建项目」可以点击，元素不再带 inert。
- **回读卡片。** 建项后刷新 `/app/projects`。`list「项目」` 下有包含项目标题的 `listitem`；在新浏览器上下文中打开，不会再弹出引导。
- **矩阵首屏。** 主画面为项目卡片列表 `getByRole("list", { name: "项目" })`，主 CTA 为顶栏「新建项目」。每格打开大厅时，`/api/v1/onboarding/status` 都应返回 `seen: true`。

## Gotchas

- 引导浮层会把背景设为 inert。浮层未关闭时，点击「新建项目」会一直等到超时。
- 引导状态保存在服务端。同一数据根第二次运行时 `seen: true`，不会出现浮层，种子截图名也会从 `lobby-after-onboarding-skip` 变为 `lobby`。
- 页面上有两个「新建项目」按钮（顶栏和空态）。用角色名称加 `data-onboarding="lobby-create-project"` 锚点定位顶栏按钮，不依赖 DOM 顺序。
