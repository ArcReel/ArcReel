import { afterEach, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { requestJson, throwIfNotOk } from "./transport";

afterEach(() => { vi.unstubAllGlobals(); });

it.each([
  ["<html>Gateway Timeout</html>", "", null],
  ["Bad gateway", "Gateway Timeout", "Gateway Timeout"],
  [JSON.stringify({ detail: "Account unavailable" }), "", "Account unavailable"],
])("preserves HTTP error diagnostics for %s", async (body, statusText, detail) => {
  const response = () => new Response(body, { status: 504, statusText });
  vi.stubGlobal("localStorage", { getItem: () => null });
  vi.stubGlobal("fetch", async () => response());
  await expect(throwIfNotOk(response(), "Upload failed")).rejects.toMatchObject({
    status: 504, message: detail ?? "Upload failed (504)",
  });
  await expect(requestJson("/example")).rejects.toMatchObject({
    status: 504, message: detail ?? `${i18n.t("errors:request_failed")} (504)`,
  });
});
