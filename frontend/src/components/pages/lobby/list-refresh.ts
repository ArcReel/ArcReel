import { ROUTE_APP_STUDIO } from "@/app-routes";
import type { RefreshProjectResult } from "@/stores/projects-store";

type ListResult = RefreshProjectResult | undefined;
export type ListMode = "initial" | "refresh" | "repair";
type ReadList = (mode: ListMode) => Promise<RefreshProjectResult>;

// 一次只显示一个大厅（或已删除项目面板）。写入可以跨页，读取只交给此刻可见的宿主。
// 新读取取消旧读取时，所有在等回执的操作都跟随最新一次读取，不能丢掉先完成的那份。
export function createListRefresh() {
  let read: ReadList | undefined;
  let latest: Promise<ListResult> | undefined;

  function subscribe(load: ReadList) {
    read = load;
    return () => {
      if (read === load) read = undefined;
    };
  }

  // 没有列表宿主时只交付写入回执，不虚报读取成功。
  function refresh(mode: ListMode = "refresh"): Promise<ListResult> | undefined {
    if (!read) return;
    const request: Promise<ListResult> = read(mode).then((result) => {
      if (latest && request !== latest) return latest;
      return read ? result : undefined;
    });
    latest = request;
    return request;
  }

  return { subscribe, refresh };
}

export const { subscribe: subscribeProjectList, refresh: invalidateProjectList } = createListRefresh();

// 通知可能在工作台里才被打开。此时回到大厅，由新挂载的列表读取。
export function retryProjectList(navigate: (path: string) => void) {
  if (!invalidateProjectList()) navigate(`~${ROUTE_APP_STUDIO}`);
}
