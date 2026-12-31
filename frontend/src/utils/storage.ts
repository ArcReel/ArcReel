function resolveStorage(kind: "local" | "session"): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return kind === "local" ? window.localStorage : window.sessionStorage;
  } catch {
    // 浏览器隐私模式或禁用存储策略下访问 storage 属性本身即会抛出 SecurityError
    return null;
  }
}

function safeGet(kind: "local" | "session", key: string): string | null {
  const storage = resolveStorage(kind);
  if (!storage) return null;
  try {
    return storage.getItem(key);
  } catch {
    // 存储读取受限时退回内存默认值
    return null;
  }
}

function safeSet(kind: "local" | "session", key: string, value: string): boolean {
  const storage = resolveStorage(kind);
  if (!storage) return false;
  try {
    storage.setItem(key, value);
    return true;
  } catch {
    // 隐私模式或配额已满（QuotaExceededError）时保留内存值继续运行
    return false;
  }
}

function safeRemove(kind: "local" | "session", key: string): boolean {
  const storage = resolveStorage(kind);
  if (!storage) return false;
  try {
    storage.removeItem(key);
    return true;
  } catch {
    // 存储受限时忽略清理失败
    return false;
  }
}

export function safeLocalStorageGet(key: string): string | null {
  return safeGet("local", key);
}

export function safeLocalStorageSet(key: string, value: string): boolean {
  return safeSet("local", key, value);
}

export function safeLocalStorageRemove(key: string): boolean {
  return safeRemove("local", key);
}

export function safeSessionStorageGet(key: string): string | null {
  return safeGet("session", key);
}

export function safeSessionStorageSet(key: string, value: string): boolean {
  return safeSet("session", key, value);
}

export function safeSessionStorageRemove(key: string): boolean {
  return safeRemove("session", key);
}
