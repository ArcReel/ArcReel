// 大厅的项目列表在找回弹窗关闭后仍然可见，订阅随列表宿主卸载。
const listeners = new Set<() => void>();

export function subscribeProjectRestored(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function notifyProjectRestored() {
  for (const listener of listeners) listener();
}
