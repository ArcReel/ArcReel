// Same expanded-list budget as lib/capabilities/duration_input.py.
const MAX_DURATION_VALUES = 1024;

export type DurationParseErrorCode =
  | "empty_segment"
  | "non_positive"
  | "unsafe_integer"
  | "too_many_values"
  | "range_inverted"
  | "unparseable";

export class DurationParseError extends Error {
  constructor(
    public readonly code: DurationParseErrorCode,
    public readonly params: Record<string, string | number> = {},
  ) {
    super(`${code}:${JSON.stringify(params)}`);
    this.name = "DurationParseError";
  }
}

export function parseDurationInput(text: string): number[] | null {
  const trimmed = text.trim();
  if (!trimmed) return null;

  const segments = trimmed.split(",", MAX_DURATION_VALUES + 1);
  const result = new Set<number>();
  let remaining = MAX_DURATION_VALUES;
  for (const raw of segments) {
    const seg = raw.trim();
    if (!seg) throw new DurationParseError("empty_segment");
    const match = /^(\d+)(?:-(\d+))?$/.exec(seg);
    if (!match) throw new DurationParseError("unparseable", { seg });
    const lo = Number(match[1]);
    const hi = Number(match[2] ?? match[1]);
    if (!Number.isSafeInteger(lo) || !Number.isSafeInteger(hi)) {
      throw new DurationParseError("unsafe_integer", { max: Number.MAX_SAFE_INTEGER });
    }
    if (lo === 0 || hi === 0) throw new DurationParseError("non_positive", { seg });
    if (hi < lo) throw new DurationParseError("range_inverted", { seg });
    const count = hi - lo + 1;
    if (count > remaining) throw new DurationParseError("too_many_values", { max: MAX_DURATION_VALUES });
    remaining -= count;
    for (let i = 0; i < count; i++) result.add(lo + i);
  }

  return [...result].sort((a, b) => a - b);
}

export function isContinuousIntegerRange(durations: readonly number[]): boolean {
  if (durations.length < 2) return false;
  const sorted = [...durations].sort((a, b) => a - b);
  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i] !== sorted[i - 1] + 1) return false;
  }
  return true;
}

export function compactRangeFormat(durations: readonly number[]): string {
  if (durations.length === 0) return "";
  const sorted = [...new Set(durations)].sort((a, b) => a - b);
  const parts: string[] = [];
  let runStart = sorted[0];
  let runPrev = sorted[0];
  for (let i = 1; i < sorted.length; i++) {
    const v = sorted[i];
    if (v === runPrev + 1) {
      runPrev = v;
    } else {
      parts.push(runStart === runPrev ? `${runStart}` : `${runStart}-${runPrev}`);
      runStart = v;
      runPrev = v;
    }
  }
  parts.push(runStart === runPrev ? `${runStart}` : `${runStart}-${runPrev}`);
  return parts.join(", ");
}

export function formatDurationsLabel(durations: readonly number[]): string {
  if (durations.length === 0) return "";
  if (isContinuousIntegerRange(durations)) {
    const sorted = [...durations].sort((a, b) => a - b);
    return `${sorted[0]}-${sorted[sorted.length - 1]}s`;
  }
  return `${[...durations].sort((a, b) => a - b).join(", ")}s`;
}
