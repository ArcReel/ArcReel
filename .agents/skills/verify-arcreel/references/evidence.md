# 取证指标、基线观察与退出码

`drive.mjs` 对矩阵中每一屏截取视口截图（`deviceScaleFactor: 1`），并记录下列度量。截图之前会等待字体加载和有限时长的动画结束，最长等待 3 秒。常态度量全部基于这张截图；键盘焦点探针在常态度量之后进行，不会污染常态证据。

## 每屏指标

| 指标（`kind`） | 判定 | 实现 |
| --- | --- | --- |
| 主画面首屏（`main_below_fold`） | 页面主体元素完整位于视口内 | locator 包围盒与视口比较，容差 1px |
| 主画面被遮挡（`main_obscured`） | 视口内主画面的中心点和四个 1/4 点，命中测试的顶层元素都是主画面本身或其后代 | `probes.mjs` 的 `operability`（`role: main`）。命中 `body` 或其他祖先、兄弟浮层都算遮挡 |
| 主 CTA 首屏可操作（`cta_not_operable_above_fold`） | 启用态：完整位于视口内，computed `pointer-events` 不为 `none`，中心点命中 CTA 本身或其后代，且 Playwright 试点击（可见、稳定、可接收事件、启用）通过。禁用态：完整位于视口内，且中心点没有被其他元素遮挡 | `operability`（`role: cta`）。禁用按钮常带 `pointer-events: none`，命中会穿透到祖先，因此禁用态只判未遮挡。禁用态 CTA 记入 `report.json` 的 `disabled_ctas` 与每屏的 `cta_state`，不判失败 |
| 文档横向溢出（`doc_overflow_x`） | `scrollWidth` ≤ 视口宽度 | 直接使用 `frontend/e2e/support/layout-probe.ts` 的 `inspectLayout` |
| 硬裁切（`clipped`） | 声明 `overflow: hidden/clip` 的容器没有内容溢出（省略号、`line-clamp`、`[data-overflow-ok]` 豁免） | 同上 |
| 越界横滚（`stray_scroll_x`） | 未声明横向滚动的区域没有出现横向滚动 | 同上 |
| 黑话与原始数据（`ui_leak`） | 可见文本和 placeholder 中不出现原始 JSON、`undefined`/`null`/`NaN`、报错堆栈、HTTP 状态、内部术语（`TaskOutput`、`dry run`、`tool_use`、`stdout` 等，以及 `…Output`/`…Result` 一类驼峰内部类型名）、内部路径与文件名（含 `.agents`、`.claude` 等点目录与 `_remaining.txt` 一类文件）、snake_case 标识符或 i18n 键 | `scanTextLeaks`。`<pre>`/`<code>` 按整块扫描，系统渲染的原始数据同样算泄漏。只豁免明确由用户撰写的内容：输入框与文本域的值、`contenteditable` 区域、`[data-user-content]`，以及 `aria-hidden` 内容 |
| 文本对比度（`text_contrast`） | 普通文本 ≥ 4.5，大字（≥24px，或 ≥18.66px 且粗体）≥ 3；空输入框的 placeholder 同样适用 | `measureContrast`：把每个文本节点的行盒（placeholder 取输入框内容区中按字体测得的文字宽度）按约 1.5em 切成网格，逐格从截图像素中取真实背景，判定值取各格对比度的低分位（p10），同时记录最差格（`min_ratio`）与不达标格数（`failing_cells`），混合或分裂背景上的局部不可读不会被平均掉。每格背景取与前景可分辨的像素中的主色，整格几乎全是前景色时（例如白字落在白底上）退回整格主色。前景色由 canvas 解析（支持 oklch/lab），不透明度取元素到根的祖先不透明度连乘，placeholder 再乘 `::placeholder` 自身的 `opacity`。跳过 inert、`aria-hidden`、禁用态元素，以及输入框中已输入的值 |
| 控件常态线索（`control_resting_affordance`） | 输入框、文本域、下拉触发器、可编辑区在常态下至少有一种可辨认线索：填充与周边对比 ≥ 1.1、边线或下划线（含 box-shadow 细线）与周边对比 ≥ 1.1，或显示对比 ≥ 3 的 placeholder。只在毫无线索时判失败，不套用固定的 3:1 描边公式；Studio Glass 的内凹底色加 rgba 细线属于有效线索 | 视觉外框取控件本身，或水平 48px、垂直 72px 范围内带边框的祖先（如输入组、Agent 输入框）。在外框四边内外各 2px 逐行、逐列采样，与外框外 5–7px 的周边主色比较。分别记录 `fill_ratio`、`edge_ratio`、`placeholder_ratio` 与命中的 `cues` |
| 键盘焦点可见（`focus_indicator`） | 可聚焦的控件与启用态主 CTA 获得键盘焦点时有清晰可见的指示：与常态相比，对比度变化 ≥ 1.5 的像素面积至少等于外框周长（相当于一圈 1px 宽的完整焦点环），焦点环、描边、轮廓或填充变化均可 | `probeFocus`：先聚焦目标，再按 Shift+Tab、Tab 用真实键盘遍历回到目标以触发 `:focus-visible`（焦点陷阱把焦点移走时，按一次键盘后再脚本聚焦，记 `method`），等待过渡结束，截取外框外扩 8px 的焦点态，blur 后截取同一区域的常态，逐像素比较。测量期间隐藏输入光标并折叠选区。另记 ≥3:1 强变化面积与 `wcag_2_4_13`（≥ 2 倍周长）供参考，不作为阻断条件。菜单展开的屏（episode-menu）不做焦点探针，因为键盘遍历会关闭菜单 |
| 焦点无法测量（`focus_unmeasured`） | 可聚焦控件在键盘遍历后焦点没有停留在目标上、截图期间焦点离开，或失焦后控件位移 | 同上，`reason` 写明原因 |
| 桌面侧栏（`sidebar_collapsed_on_desktop`） | 桌面档的概览页侧栏为展开态 | 概览页没有「展开侧栏」按钮 |
| 主题生效（`theme_not_applied`）、引导状态（`onboarding_not_seen`） | `.dark` 类与目标主题一致；种子阶段跳过引导后，新会话的 `/api/v1/onboarding/status` 返回 `seen: true` | 前者每屏检查，后者在每格打开大厅时检查 |
| 网络与控制台（`network_or_console`） | 没有 HTTP ≥400 响应、`pageerror` 或控制台错误 | 种子、主题、矩阵、窄窗各阶段按浏览器上下文收集 |
| 持久化（`persistence`）、主题持久化（`theme_persistence`） | 刷新或新会话后能回读种子数据；`project.json` 含标题，`source/episode_1.txt` 的内容等于原文；主题偏好刷新后保持 | 种子与主题阶段检查 |
| 向导（`wizard_initial_focus`、`wizard_cancel_changed_projects`） | 打开向导时标题框获得焦点；取消后仍在大厅，项目卡片数与落盘项目目录数不变 | 种子阶段与每格 create-wizard 屏 |
| 窄窗探针（`narrow_*`） | 见 [主题与外壳](../features/theme-and-shell.md) | 只判断可操作性 |
| 驱动失败（`drive_failed`）、实例不健康（`instance_unhealthy`） | 格或阶段没有走完；开跑前或失败后复检的 Doctor 未通过 | 驱动失败的单元记为未覆盖 |

修改 `probes.mjs` 或 `verdict.mjs` 后运行 `node $S/selftest.mjs`。它用合成页面校验：

- 文本：`#777` 低于 4.5、`#767676` 达到 4.5、oklch 深底暗字判低、渐变底上的半透明字按像素合成、粗体密集 CJK 字形不被当成背景；对抗用例「70% 黑 / 30% 白分裂背景上的白字」与「祖先 `opacity: 0.2` 的黑字」判失败。
- placeholder：淡色 placeholder 低于 4.5；对抗用例 `::placeholder { opacity: 0.15 }` 判失败，不透明 placeholder 通过。
- 控件：Studio Glass 深色内凹输入（常态填充约 1.35:1、rgba 细线、`:focus-visible` 焦点环）常态与键盘焦点均通过，且经由真实键盘遍历获得焦点；对抗用例「`outline: none` 且无其他焦点变化」判焦点不可见；无填充、无边线、无 placeholder 的就地编辑字段判常态无线索。
- 可操作性：对抗用例「`pointer-events: none` 的启用按钮」（命中测试穿透到 `body`）判不可操作；禁用按钮单列为可见且未遮挡；被浮层盖住的主画面判遮挡，浮层下的按钮判不可操作。
- 泄漏：`TaskOutput`、`dry run`、`_remaining.txt`、`.agents/.claude`、`<pre>`/`<code>` 中的原始 JSON 逐条命中；同样的字符串放在 `textarea`、`[data-user-content]`、`contenteditable` 中不报；正常中文文案不被误报。
- 分级：基线只按精确谓词匹配（同明细换 kind、换路径、换状态码都算阻断）；退出码按下文优先级计算。

## 退出码

`drive.mjs` 的退出码与 `report.json` 的 `status` 一一对应，qa-verifier 据此判定，无需再人工对照基线表：

| 退出码 | `status` | 含义 |
| --- | --- | --- |
| 0 | `pass` | 请求的矩阵全部覆盖（`coverage_complete: true`），且 `blocking_count` 为 0；基线观察可以存在 |
| 1 | `blocking` | 覆盖完整，存在至少一个阻断发现项（视觉、功能、网络、持久化等任一类） |
| 2 | —（不写报告） | 参数非法：缺少 `--data-dir`、主题或视口列表为空或格式错误、证据目录位置非法。未驱动 |
| 3 | `incomplete` | 请求的矩阵有未完成的格或阶段（驱动失败），失败后复检的 Doctor 仍通过。`coverage.missing` 列出缺失单元。即使已有阻断发现，也以 3 结束：结果不完整，不能作为通过或打回的最终依据，修复驱动问题后重跑 |
| 4 | `aborted_unhealthy` | 开跑前的 Doctor 门禁或失败后的复检未通过，剩余矩阵已中止。按 Doctor 的失败项处理（通常 stop 后重新 launch）再重跑 |

优先级：4 > 3 > 1 > 0。`coverage_complete` 以本次请求的矩阵为准；用 `--themes`、`--viewports`、`--no-narrow`、`--project` 缩小矩阵时，`matrix.full` 为 `false`，全量 QA 要求 `matrix.full: true` 且退出码为 0。

## 当前基线观察

基线来自无供应商的本地隔离实例上的完整矩阵（浅色和深色 × 4 个桌面档 + 4K，每格 6 屏，共 60 屏），另加种子阶段的引导浮层与两个主题的窄窗探针。运行时的 commit 见 `report.json` 的 `target_commit`。`verdict.mjs` 的 `BASELINE` 是基线的唯一判定来源，下表是它的说明；两者须同步修改。

| 编号 | 发现项与精确谓词 | 范围 | 判定 |
| --- | --- | --- | --- |
| B-1 | 项目概览「故事设定」中的梗概、类型、主题、世界观是无边框的就地编辑字段，填充与边线与周边的对比度约为 1.0 | 每格的 overview 与 episode-menu | 不在 `BASELINE` 中。种子项目的这些字段为空，显示 placeholder，常态线索为 `placeholder`，所以不报。字段填写后将失去全部常态线索；B 线重塑时决定其常态呈现，届时用已填写的项目复验 |
| B-2 | `kind = control_resting_affordance`，位置匹配 `^(light｜dark)/<W>x<H>/episode$`，明细 `el = textarea[本集原文]`、`frame = self`、`cues = []` | 每格的 episode 屏 1 条 | B 线设计观察：分集页「本集原文」是无边框就地编辑的 textarea，已有内容，常态填充与边线对比约 1.0，用户无法辨认可以编辑。键盘焦点环可见。交给 B 线在重塑时决定 |
| B-3 | `kind = network_or_console`，位置匹配 `seed`、`<theme>/<W>x<H>` 或 `<theme>/1024x768-narrow`，明细全等匹配 `HTTP 422 GET /api/v1/projects/<项目名>/video-capabilities` | 种子阶段，以及每个进入项目页面的浏览器上下文 | 无视频供应商时该接口返回 422，并触发控制台资源错误。无供应商实例的已知行为，界面上没有可见报错。待确认该接口是否应返回空能力，而不是 422 |
| U-1 | 视频画面上玻璃控制浮层的真实背景对比度未覆盖 | 分镜与视频预览 | 无法验证：需要真实生成的视频（付费供应商），归部署冒烟或已配置供应商的实例 |
| U-2 | 引导浮层只在浅色 1440×900 下度量 | 首次引导 | 引导在每个数据根中只出现一次。其他主题与视口需要从设置的「通用」分区重新播放引导，再手工复验 |

复验时，不匹配 `BASELINE` 谓词的发现项都是新问题。
