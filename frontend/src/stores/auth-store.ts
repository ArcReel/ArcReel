import { create } from "zustand";
import { getToken, setToken as saveToken, clearToken, parseAuthStatus, tokenSubject } from "@/utils/auth";

interface AuthState {
  sessionVersion: number;
  token: string | null;
  username: string | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  initialize: () => void;
  login: (token: string, username: string) => void;
  logout: () => void;
  setLoading: (loading: boolean) => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  sessionVersion: 0,
  token: null,
  username: null,
  isAuthenticated: false,
  isLoading: true,

  initialize: () => {
    const token = getToken();
    if (token) {
      set({ token, username: tokenSubject(token), isAuthenticated: true, isLoading: false });
      return;
    }
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 5000);
    fetch("/api/v1/auth/status", { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) throw new Error(`status ${res.status}`);
        const { enabled } = parseAuthStatus(await res.json());
        if (!enabled) {
          set({ isAuthenticated: true });
        }
      })
      .catch((err) => {
        console.warn("[auth] /auth/status fetch failed; defaulting to login", err);
      })
      .finally(() => {
        clearTimeout(timeoutId);
        set({ isLoading: false });
      });
  },

  login: (token, username) => {
    saveToken(token);
    set((s) => ({ sessionVersion: s.sessionVersion + 1, token, username, isAuthenticated: true, isLoading: false }));
  },

  logout: () => {
    clearToken();
    set((s) => ({ sessionVersion: s.sessionVersion + 1, token: null, username: null, isAuthenticated: false }));
  },

  setLoading: (isLoading) => set({ isLoading }),
}));
