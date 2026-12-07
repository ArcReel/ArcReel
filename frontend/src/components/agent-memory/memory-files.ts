import type { AgentMemoryOverview, AgentMemoryScope, AgentMemoryType } from "@/types/agent-memory";
import { parseIsoTimestamp } from "@/utils/date-format";

const WIKI_INDEX_FILENAME = "index.md";
const LEGACY_INDEX_FILENAME = "MEMORY.md";
const WIKI_LOG_FILENAME = "log.md";
export const INDEX_LINE_LIMIT = 200;

export const MEMORY_FILE_PARAM = "file";
export const NEW_MEMORY_FILE = "new";

const FILENAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._() -]*\.md$/;
const FILENAME_MAX_LENGTH = 100;

export function isIndexFilename(name: string): boolean {
  return name === WIKI_INDEX_FILENAME || name === LEGACY_INDEX_FILENAME;
}

export type MemoryEntry =
  | { kind: "index"; name: string; lineCount: number; overLimit: boolean }
  | { kind: "log"; name: string; lineCount: number; modifiedAt: string | null }
  | {
      kind: "topic";
      name: string;
      description: string | null;
      type: AgentMemoryType | null;
      modifiedAt: string;
      links: string[];
    };

export function memoryEntries(overview: AgentMemoryOverview | null): MemoryEntry[] {
  if (!overview) return [];
  const topics = [...overview.files]
    .sort((a, b) => parseIsoTimestamp(b.modified_at).getTime() - parseIsoTimestamp(a.modified_at).getTime())
    .map<MemoryEntry>((file) => ({
      kind: "topic",
      name: file.name,
      description: file.frontmatter?.description ?? null,
      type: file.frontmatter?.type ?? null,
      modifiedAt: file.modified_at,
      links: file.links ?? [],
    }));
  const index: MemoryEntry[] = overview.index.exists
    ? [
        {
          kind: "index",
          name: overview.index.filename ?? LEGACY_INDEX_FILENAME,
          lineCount: overview.index.line_count,
          overLimit: overview.index.over_limit,
        },
      ]
    : [];
  const log: MemoryEntry[] = overview.log?.exists
    ? [
        {
          kind: "log",
          name: overview.log.filename || WIKI_LOG_FILENAME,
          lineCount: overview.log.line_count,
          modifiedAt: overview.log.modified_at,
        },
      ]
    : [];
  return [...index, ...log, ...topics];
}

export function resolveWikiLinkTarget(target: string, entries: MemoryEntry[]): string | null {
  const normalized = target.trim().toLowerCase().replace(/\.md$/, "");
  if (!normalized) return null;
  const candidate = `${normalized}.md`;
  const matched = entries.find((entry) => entry.name.toLowerCase() === candidate);
  return matched?.name ?? null;
}

export type MemorySelection = { kind: "file"; entry: MemoryEntry } | { kind: "new"; empty: boolean };

export function resolveSelection(param: string | null, entries: MemoryEntry[]): MemorySelection {
  if (param === NEW_MEMORY_FILE) return { kind: "new", empty: entries.length === 0 };
  const entry = entries.find((item) => item.name === param) ?? entries[0];
  return entry ? { kind: "file", entry } : { kind: "new", empty: true };
}

export type NewNameProblem = "invalid" | "duplicate";

export function checkNewName(name: string, entries: MemoryEntry[]): NewNameProblem | null {
  if (name.length > FILENAME_MAX_LENGTH || !FILENAME_PATTERN.test(name)) return "invalid";
  const folded = name.toLowerCase();
  if (entries.some((entry) => entry.name.toLowerCase() === folded)) return "duplicate";
  return null;
}

export function newFileTemplate(
  filename: string,
  level: AgentMemoryScope["level"],
  description: string,
  body: string,
): string {
  const name = filename.replace(/\.md$/, "");
  return `---\nname: ${name}\ndescription: ${description}\ntype: ${level}\n---\n\n${body}\n`;
}

export function memoryFilePath(dir: string, filename: string): string {
  return dir ? `${dir.replace(/\/+$/, "")}/${filename}` : filename;
}
