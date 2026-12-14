const TOKEN_KEY = "arcreel_auth_token";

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
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string): void {
  // react-doctor-disable-next-line react-doctor/auth-token-in-web-storage -- 后端为 OAuth2 Bearer，浏览器外的客户端共用同一 token；改 httpOnly cookie 需另建 cookie 认证与 CSRF 防护，XSS 防线在输出转义与 CSP
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY);
}

export function getAuthHeader(): string | null {
  const token = getToken();
  return token ? `Bearer ${token}` : null;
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
