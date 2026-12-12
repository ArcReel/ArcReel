# 前端实施约定

改动原语、Agent 面板或前端 API 替身时读相应小节。前端结构与数据边界见[架构说明](../../website/docs/dev/architecture.md#frontend-layer)，审查规则见[前端规范](../standards/frontend.md)。

## 安装原语

哪个改动首次用到某个原语，就由它执行 `pnpm exec shadcn add <组件>`（使用 `package.json` 锁定的 `shadcn` 版本），并一起提交 CLI 引入的依赖。暂时用不到的原语不预装，knip 会报告未使用的文件和依赖。需要统一改造的成套原语（如各类弹层）可以先于使用方安装，未被引用的文件在 `knip.jsonc` 的 `ignore` 中临时登记，由首个使用方删除该条。已安装的组件不用 `--overwrite`：组件源码来自线上 registry，锁定版本固定不了组件内容，覆盖会冲掉本地改动。

## Base UI 与 Radix 的差异

shadcn 文档与社区示例大多基于 Radix，而本仓库的原语底层采用 Base UI（`components.json` 中的 `style` 为 `base-nova`）。以下差异无法通过类型检查发现：

- `modal` 模式的 Popover，Popup 内部必须包含 Close。
- Portal 会额外渲染一层 `<div>`，依赖 DOM 层级的选择器和样式需相应调整。
- Combobox、Select 的弹层在点击后异步打开，测试中用 `findByRole("listbox")` 或 `findByRole("option")` 等待。Combobox 的搜索框在弹层内，触发按钮带 `role="combobox"`。
- Checkbox、Radio 渲染为带角色的 `span`，禁用态是 `aria-disabled="true"`，`toBeDisabled()` 不成立。
- Collapsible 收起时卸载面板内容：先点开触发按钮再查询面板里的元素，展开状态看触发按钮的 `aria-expanded`。
- Slider 的滑块在 jsdom 中按角色查不到，需要角色测试的单值滑杆保留原生 `<input type="range">`。

上述未列出的组件，首次使用时请先在浏览器中实测键盘操作、焦点流转和关闭行为。

## 原语样式

`shadcn/no-restyle` 保护原语的间距、形状与滤镜/透明度等任意效果，同时放行布局类名与设计系统内已定义的语义色（排除硬编码黑白颜色类如 `bg-black`/`text-white`）、阴影（`shadow`）、背景模糊（`backdrop-blur`）、排版（`typography`、`num`、`display-serif`）以及表面/玻璃工具类（`glass-*`、`surface-*`），不必再为绕过 lint 在原语外滥套无意义的 `div`；原始色值（`no-raw-colors`）、内联样式（`no-inline-styles`）与非布局任意值仍由 lint 拦截。折叠触发器写成 `<CollapsibleTrigger render={<Button variant="ghost" size="sm" />}>`，展开图标用 `group-aria-expanded/button:rotate-90` 旋转。

`render` 传入 `Button` 等原语组件时，它上面的类名按该组件的契约核对；传入原生元素或 `Link` 等非原语组件时，按外层原语核对。自身不带样式的触发器与 `Collapsible` 登记在 `eslint.config.js` 的 `UNSTYLED_PRIMITIVES`，不限类别。

## 测试打桩

新增出站调用经 `API` class，测试才能在这一层打桩：`vi.spyOn(API, method)`。`api.ts` 本体的测试用手写 fetch / Response stub。单元测试与页面级套件（回放录制替身，见 `docs/standards/testing.md`）都不引入 msw。SSE 用 `src/test/fakeSseStream.ts` 的 `FakeSseStream`，由 `API.openProjectEventStream` / `API.openAssistantEntriesStream` 的 spy 返回；`openSseStream` 与 `api.ts` 的流式封装用 `src/test/fakeSseFetch.ts`。

## Agent 面板

- 消息区由 [MessageScroller](../../frontend/src/components/ui/message-scroller.tsx) 处理贴底跟随、上翻停止和跳到最新。发送消息或提交回答后用 `MessageFlowHandle.scrollToEnd()` 跟随回复。保持视口 `overflow-anchor: none`，以正常布局测量消息高度。为消息项启用 `content-visibility: auto` 会让异步 Markdown 的高度变化被误判成用户上翻。
- 合并与过滤消息只在 [buildDisplayItems](../../frontend/src/components/copilot/chat/display-items.ts) 处理，并覆盖单元测试。压缩摘要和子 Agent 推断终态按[条目子类型](../../frontend/src/utils/agent/entry-projection.ts)投影。
- 工序统一用 [WorkRow](../../frontend/src/components/copilot/chat/WorkRow.tsx)。新增 ArcReel MCP 工具时登记 `tool_name_<id>` 和[摘要格式](../../frontend/src/components/copilot/chat/arcreel-tool-summaries.ts)，摘要只展示有意义的对象信息。
- 失败卡片只为查看期间新到达的失败设置 `role="alert"`，用 store 的 `historySeq` 判定历史边界。
- [问卷](../../frontend/src/components/copilot/AgentQuestionnaire.tsx)占用输入框的位置，输入框隐藏并保持挂载，只有题目区滚动。会话历史打开时占用消息区。
- 新旧工作台共用 [AgentConversation](../../frontend/src/components/copilot/AgentConversation.tsx)（消息流、问卷、审批、输入框），外壳只负责标题、开合与导航。新工作台的会话运行时由壳层挂载一次，经 `useStudioAgent()` 取用，不要在挂载位里再调用 `useAssistantSession`。会话列表只在侧栏；地址的 `?session=&approval=` 是打开哪个会话、定位哪张审批的唯一来源。
- 计划（TodoWrite）跟随消息流，只渲染最新一版的 [PlanCard](../../frontend/src/components/copilot/PlanCard.tsx)。新工作台的子 Agent 列在面板顶部，点开后以只读视图替换消息区，输入框隐藏但保持挂载，草稿不丢；子 Agent 发起的审批仍在父会话处理。
- 生成类审批的估算请求由服务端随审批下发（`estimate_request`），卡片与付费按钮共用 `generation/estimate`；价格未知照常显示、不阻止批准。卡片上的对象来自这次调用的参数，定位走 `openFocus`，不读取画布当前选中项。
- 外部预填（`assistant-store.setInput`）只在输入框为空时填入，已有草稿时追加到末尾；面板关闭时写入的预填由输入框挂载时接上。未发送的草稿按 `composerDraftKey`（项目 + 会话）存在 `composerDrafts`，输入框切换 key 时读取对应草稿，并丢弃上一会话仍在转码的图片，关闭面板或换会话再回来都会还原，不会串到别的会话。新工作台把画布选中项作为草稿引用附在消息末尾：输入框为空时跟随选中项，首次输入时冻结并随草稿按同一 key 保存，之后选中项变化只提示并可一键改绑。
