import { lazyNamed } from "@/utils/lazy-component";

// 大厅卡片也会触发预取，独立声明以免依赖大厅自身的路由模块。
export const StudioWorkbench = lazyNamed(() => import("@/components/studio/StudioWorkbench"), "StudioWorkbench");
export const preloadWorkbench = StudioWorkbench.preload;
