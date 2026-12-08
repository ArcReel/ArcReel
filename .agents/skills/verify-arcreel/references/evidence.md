# 取证指标与基线观察

`drive.mjs` 对矩阵中每一屏截取视口截图（`deviceScaleFactor: 1`），并记录下列度量。截图之前会等待字体加载和有限时长的动画结束，最长等待 3 秒。

## 每屏指标

| 指标（`findings.kind`） | 判定 | 实现 |
| --- | --- | --- |
| 主画面首屏（`main_below_fold`） | 页面主体元素完整位于视口内 | locator 包围盒与视口比较，容差 1px |
| 主 CTA 首屏可操作（`cta_not_operable_above_fold`） | 主操作完整位于视口内，且在中心点命中测试时没有被遮挡 | 取 `elementsFromPoint` 的顶层元素，它须是 CTA 本身、CTA 的后代或祖先。禁用态 CTA 只要求可见且未被遮挡 |
| 文档横向溢出（`doc_overflow_x`） | `scrollWidth` ≤ 视口宽度 | 直接使用 `frontend/e2e/support/layout-probe.ts` 的 `inspectLayout` |
| 硬裁切（`clipped`） | 声明 `overflow: hidden/clip` 的容器没有内容溢出（省略号、`line-clamp`、`[data-overflow-ok]` 豁免） | 同上 |
| 越界横滚（`stray_scroll_x`） | 未声明横向滚动的区域没有出现横向滚动 | 同上 |
| 黑话与原始数据（`ui_leak`） | 可见文本和 placeholder 中不出现原始 JSON、`undefined`/`null`/`NaN`、报错堆栈、HTTP 状态、内部路径与文件名、snake_case 标识符或 i18n 键 | `probes.mjs` 的 `scanTextLeaks`，跳过输入框的值、`code`/`pre` 与 `aria-hidden` 内容 |
| 文本对比度（`text_contrast`） | 普通文本 ≥ 4.5，大字（≥24px，或 ≥18.66px 且粗体）≥ 3；空输入框的 placeholder 同样适用 | `measureContrast`：取每个文本节点的行盒（placeholder 取输入框内区），从截图像素中取主色作为真实背景；前景色（placeholder 取 `::placeholder`）由 canvas 解析（支持 oklch/lab），按祖先不透明度合成到真实背景上。玻璃、渐变、浮层下方的背景都按实际渲染结果计算。跳过 inert、`aria-hidden`、禁用态元素，以及输入框中已输入的值 |
| 控件边界（`control_contrast`） | 输入框、文本域和下拉触发器在常态下可以辨认：边线或填充与周边的对比度 ≥ 3（WCAG 1.4.11） | 视觉外框取控件本身，或水平 48px、垂直 72px 范围内带边框的祖先（如输入组、Agent 输入框）。逐行采样边线像素，与外框外 2px 的周边主色比较 |
| 桌面侧栏（`sidebar_collapsed_on_desktop`） | 桌面档的概览页侧栏为展开态 | 概览页没有「展开侧栏」按钮 |
| 主题生效（`theme_not_applied`）、引导状态（`onboarding_not_seen`） | `.dark` 类与目标主题一致；种子阶段跳过引导后，新会话的 `/api/v1/onboarding/status` 返回 `seen: true` | 前者每屏检查，后者在每格打开大厅时检查 |
| 网络与控制台（`network_or_console`） | 没有 HTTP ≥400 响应、`pageerror` 或控制台错误 | 种子、主题、矩阵、窄窗各阶段按浏览器上下文收集 |
| 持久化（`persistence`）、主题持久化（`theme_persistence`） | 刷新或新会话后能回读种子数据，且数据已落盘；主题偏好刷新后保持 | 种子与主题阶段检查 |
| 窄窗探针（`narrow_*`） | 见 [主题与外壳](../features/theme-and-shell.md) | 只判断可操作性 |

修改 `probes.mjs` 后运行 `node $S/selftest.mjs`。它用合成页面校验以下判定：`#777` 低于 4.5、`#767676` 达到 4.5、oklch 深底暗字判为低对比、渐变底上半透明字按像素合成、淡 placeholder 低于 4.5、淡边框输入低于 3、输入组按外框取样；同时确认泄漏规则全部命中，正常中文文案不被误报。

## 当前基线观察

基线来自无供应商的本地隔离实例上的完整矩阵（浅色和深色 × 4 个桌面档 + 4K，每格 6 屏，共 60 屏），另加种子阶段的引导浮层。运行时的 commit 见 `launch.json` 的 `build_commit`。在这 60 屏和引导浮层上，主画面与主 CTA 都位于首屏内且可以操作；没有横向溢出、硬裁切、越界横滚、黑话泄漏，文本和 placeholder 的对比度也没有失败项（最低 4.70）。主题持久化与窄窗探针全部通过。复验时，下表以外的发现项都是新问题。

| 编号 | 发现项 | 范围 | 判定 |
| --- | --- | --- | --- |
| B-1 | 项目概览「故事设定」中的梗概、类型、主题、世界观是无边框的就地编辑字段，常态下边界与周边的对比度约为 1.0 | 每格的 overview 与 episode-menu（菜单打开时概览仍可见），每屏 4 条 | B 线设计观察：常态下用户无法辨认这些字段可以编辑。交给 B 线在重塑时决定 |
| B-2 | 分集页「本集原文」是无边框就地编辑的 textarea，对比度约为 1.0 | 每格的 episode | 同 B-1 |
| B-3 | 没有视频供应商时，`GET /api/v1/projects/<项目名>/video-capabilities` 返回 422，并触发控制台资源错误 | 种子阶段，以及每格进入项目的页面 | 无供应商实例的已知行为，界面上没有可见报错。待确认该接口是否应返回空能力，而不是 422 |
| U-1 | 视频画面上玻璃控制浮层的真实背景对比度未覆盖 | 分镜与视频预览 | 无法验证：需要真实生成的视频（付费供应商），归部署冒烟或已配置供应商的实例 |
| U-2 | 引导浮层只在浅色 1440×900 下度量 | 首次引导 | 引导在每个数据根中只出现一次。其他主题与视口需要从设置的「通用」分区重新播放引导，再手工复验 |
