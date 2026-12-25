import { safeSessionStorageGet, safeSessionStorageRemove, safeSessionStorageSet } from "@/utils/storage";

const freshKey = (project: string) => `arcreel:fresh-project:${project}`;
const sampleTourKey = (project: string) => `arcreel:sample-tour:${project}`;

/** 新建弹窗刚建好的项目：首次进入工作台时可以自动打开 Agent 面板一次。 */
export function markFreshProject(project: string) {
  safeSessionStorageSet(freshKey(project), "1");
}

export function takeFreshProject(project: string): boolean {
  if (!safeSessionStorageGet(freshKey(project))) return false;
  safeSessionStorageRemove(freshKey(project));
  return true;
}

/** 从引导入口首次打开示例项目：进入工作台后自动启动四阶段核心流程微导览一次。 */
export function markSampleTourPending(project: string) {
  safeSessionStorageSet(sampleTourKey(project), "1");
}

export function hasSampleTourPending(project: string): boolean {
  return Boolean(safeSessionStorageGet(sampleTourKey(project)));
}

export function takeSampleTourPending(project: string): boolean {
  if (!safeSessionStorageGet(sampleTourKey(project))) return false;
  safeSessionStorageRemove(sampleTourKey(project));
  return true;
}
