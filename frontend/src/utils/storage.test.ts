import { afterEach, expect, it, vi } from "vitest";
import { sseHeaders, withAuth } from "@/api/transport";
import { useAuthStore } from "@/stores/auth-store";
import { clearToken, setToken } from "./auth";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  clearToken();
  useAuthStore.setState(useAuthStore.getInitialState(), true);
});

it("checks the server on startup and keeps login local to the page when storage is blocked", async () => {
  vi.spyOn(window, "localStorage", "get").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ enabled: true })));
  const auth = useAuthStore.getState();
  auth.initialize();
  await vi.waitFor(() => expect(useAuthStore.getState().isLoading).toBe(false));
  expect(useAuthStore.getState().isAuthenticated).toBe(false);
  expect(fetch).toHaveBeenCalledWith("/api/v1/auth/status", expect.anything());

  auth.login("temporary", "alice");
  expect(new Headers(withAuth().headers).get("Authorization")).toBe("Bearer temporary");
  expect(new Headers(sseHeaders()).get("Authorization")).toBe("Bearer temporary");
  auth.logout();
  expect(new Headers(withAuth().headers).has("Authorization")).toBe(false);
  expect(new Headers(sseHeaders()).has("Authorization")).toBe(false);
});

it("does not reuse the previous account after a token write exceeds quota", () => {
  setToken("previous");
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("full", "QuotaExceededError");
  });
  setToken("current");
  expect(new Headers(withAuth().headers).get("Authorization")).toBe("Bearer current");
  expect(localStorage.getItem("arcreel_auth_token")).toBeNull();
});
