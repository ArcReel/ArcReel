import { safeSessionStorageGet, safeSessionStorageRemove, safeSessionStorageSet } from "@/utils/storage";

const key = (project: string) => `arcreel:fresh-project:${project}`;

/** 新建弹窗刚建好的项目：首次进入工作台时可以自动打开 Agent 面板一次。 */
export function markFreshProject(project: string) {
  safeSessionStorageSet(key(project), "1");
}

export function takeFreshProject(project: string): boolean {
  if (!safeSessionStorageGet(key(project))) return false;
  safeSessionStorageRemove(key(project));
  return true;
}
