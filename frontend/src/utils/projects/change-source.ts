import type { ChangeSource } from "@/types";

// sessionStorage is cloned when duplicating a tab. A document-local ID keeps those windows distinct.
export const clientWindowId = Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");

export function isCurrentWindowChange(origin: ChangeSource): boolean {
  return origin.kind === "webui" && origin.window_id === clientWindowId;
}
