// @vitest-environment jsdom
import { afterAll, expect, it, vi } from "vitest";

vi.stubGlobal("localStorage", undefined);
afterAll(() => vi.unstubAllGlobals());
await import("./setup");

it("initializes the test language even if jsdom has no local storage", () => {
  expect(window.localStorage.getItem("i18nextLng")).toBe("zh");
});
