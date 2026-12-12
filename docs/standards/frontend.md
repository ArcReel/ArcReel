---
paths:
  - "frontend/src/**"
---

# 前端

改动原语、Agent 面板或前端 API 替身时，另见[前端实施约定](../agents/frontend.md)。

### 双主题语义 token 与真实背景可读性核验

- **双主题语义一致**：浅色与深色均为一等公民；危险态用 `destructive`，警告/过期用 `warn`，资产/集/单元身份色经 `episodeHue` / `unitHue` / `assetColor` 取值；控制与导航浮层可用语义磨砂样式（旧工作台用 `backdrop-blur-*`；新工作台在 Studio Glass 作用域内用 `glass-surface`、`glass-media`，定义见 `frontend/src/css/studio-glass.css`），内容浮岛保持实体不透明表面（`surface-*`）。
- **真实背景可读性**：文字、占位符（`muted-foreground` 保持完整不透明度）及控件普通态与焦点态的视觉可读性与可识别度，必须在真实渲染背景上核验（含叠加在亮/暗视频画面上的磨砂控制浮层）。

### 编辑单元保存、唯一离开拦截与写后刷新门控

- **保存后生成**：编辑单元有未保存修改时，生成入口调用 `unit.saveAndGenerate(generate, { confirm })`，先保存成功再生成，避免丢改或按旧输入计费。
- **唯一离开拦截**：未保存拦截统一接入 `LeaveGuardProvider`：自管表单经 `useLeaveGuard({ dirty, saving, save, discard })` 如实上报状态，非路由切换经 `useConfirmLeave()`，自动跳转前查 `useHasUnsavedChanges()`，路由跳转统一经 wouter。
- **写后刷新门控**：写入后刷新统一经 `refreshAfterWrite`；仅在结算值为 `success` 后报告成功或提供依赖新数据的后续动作（如撤销、定位）。

### 资源占用复核与计费写请求隔离取消

- **资源占用复核**：随资源占用禁用的操作在打开弹层时校验、提交时经 `isResourceBusy(kind, projectName, resourceId)` 复核最新占用态，并同步禁用同卡片兄弟控件及在途本地写请求。
- **计费写请求不挂 UI 取消信号**：有副作用或计费的创建/写入请求不绑定页面卸载或视图切换的 `AbortSignal`；耗时操作完成时若用户已离开原页，改推带操作入口的结果提示，不强行跳回也不静默丢失结果。
