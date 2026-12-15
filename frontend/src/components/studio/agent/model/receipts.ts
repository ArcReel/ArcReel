import type { ContentBlock } from "@/types";
import { tryParseJson } from "@/utils/json";

export interface ScriptReceipt {
  kind: "edit";
  episode: number;
  script: string;
  revision: number;
  ids: string[];
  preview: { shot_id: string; before: string; after: string; thumbnail: string | null } | null;
}
export interface BatchReceipt {
  kind: "batch";
  id: string;
  total: number;
  done: number;
  failed: number;
  skipped: number;
  targets: string[];
}

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// The MCP envelope ends with a single JSON text block, after an optional summary.
export function toolReceipt(block: ContentBlock): ScriptReceipt | BatchReceipt | null {
  if (!block.result || !/^mcp(?:__arcreel__|_arcreel_)/.test(block.name ?? "")) return null;
  const result = block.result.trimEnd();
  const parsed = tryParseJson(result.slice(result.lastIndexOf("\n") + 1));
  if (!parsed.ok || !object(parsed.value)) return null;
  const { script_patch: edit, generation_batch: batch } = parsed.value;
  if (object(edit) && edit.success === true && !block.is_error && typeof edit.episode === "number" &&
      typeof edit.script === "string" && typeof edit.revision === "number" && edit.revision !== edit.before_revision &&
      Array.isArray(edit.affected_ids) && edit.affected_ids.every(id => typeof id === "string")) {
    const p = edit.preview;
    const preview = object(p) && typeof p.shot_id === "string" && typeof p.before === "string" && typeof p.after === "string"
      ? { shot_id: p.shot_id, before: p.before, after: p.after, thumbnail: typeof p.thumbnail === "string" ? p.thumbnail : null } : null;
    return { kind: "edit", episode: edit.episode, script: edit.script, revision: edit.revision, ids: edit.affected_ids, preview };
  }
  if (object(batch) && typeof batch.batch_id === "string" && object(batch.counts) &&
      Array.isArray(batch.members) && Array.isArray(batch.skipped)) {
    const { total, succeeded, failed } = batch.counts;
    if (typeof total !== "number" || typeof succeeded !== "number" || typeof failed !== "number") return null;
    return { kind: "batch", id: batch.batch_id, total, done: succeeded, failed, skipped: batch.skipped.length,
      targets: batch.members.flatMap(row => object(row) && typeof row.unit_id === "string" ? [row.unit_id] : []) };
  }
  return null;
}
