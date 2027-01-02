export type AgentMemoryScope = { level: "user" } | { level: "project"; projectName: string };

export const MEMORY_KINDS = ["preference", "fact", "decision", "constraint", "style"] as const;
export type MemoryKind = typeof MEMORY_KINDS[number];

export interface MemoryInput {
  text: string;
  kind: MemoryKind;
  why: string | null;
}

export interface MemoryFact extends MemoryInput {
  id: string;
  previous: (MemoryInput & { updated_at: string }) | null;
  scope: "global" | "project";
  project_name: string | null;
  origin: "user" | "agent" | "migrated";
  status: "active" | "archived";
  created_at: string;
  updated_at: string;
}

export interface MemoryOverview {
  enabled: boolean;
  global_enabled: boolean;
  total_active: number;
  archived_count: number;
  overflow_count: number;
  archived_facts: MemoryFact[];
  facts: MemoryFact[];
}
