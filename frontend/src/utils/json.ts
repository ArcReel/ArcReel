export type JsonParseResult =
  | { ok: true; value: unknown }
  | { ok: false };

export function tryParseJson(raw: string): JsonParseResult {
  try {
    return { ok: true, value: JSON.parse(raw) as unknown };
  } catch {
    return { ok: false };
  }
}
