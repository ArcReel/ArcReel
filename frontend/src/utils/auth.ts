import { safeLocalStorageGet, safeLocalStorageRemove, safeLocalStorageSet } from "./storage";

const TOKEN_KEY = "arcreel_auth_token";
// 存储受限时仅在本页维持会话。undefined 表示可读取存储，null 表示本页已退出。
let pageToken: string | null | undefined;

export interface AuthStatus {
  enabled: boolean;
}

export function parseAuthStatus(payload: unknown): AuthStatus {
  if (typeof payload !== "object" || payload === null || !("enabled" in payload) || typeof payload.enabled !== "boolean") {
    throw new Error("invalid /auth/status payload");
  }
  return { enabled: payload.enabled };
}

export function getToken(): string | null {
  return pageToken === undefined ? safeLocalStorageGet(TOKEN_KEY) : pageToken;
}

export function setToken(token: string): void {
  if (safeLocalStorageSet(TOKEN_KEY, token)) {
    pageToken = undefined;
  } else {
    safeLocalStorageRemove(TOKEN_KEY);
    pageToken = token;
  }
}

export function clearToken(): void {
  pageToken = safeLocalStorageRemove(TOKEN_KEY) ? undefined : null;
}

/** 读取登录令牌里的用户名（JWT 的 sub），只用于显示，不做校验；令牌由服务端在每次请求时校验。 */
export function tokenSubject(token: string | null): string | null {
  const payload = token?.split(".")[1];
  if (!payload) return null;
  try {
    const bytes = atob(payload.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(payload.length / 4) * 4, "="));
    const json = new TextDecoder().decode(Uint8Array.from(bytes, (char) => char.charCodeAt(0)));
    const decoded: unknown = JSON.parse(json);
    if (typeof decoded !== "object" || decoded === null || !("sub" in decoded)) return null;
    const { sub } = decoded;
    return typeof sub === "string" && sub ? sub : null;
  } catch {
    return null;
  }
}
