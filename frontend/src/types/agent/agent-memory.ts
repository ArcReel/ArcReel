export type AgentMemoryType = "user" | "feedback" | "project" | "reference";

export interface AgentMemoryFrontmatter {
  name: string | null;
  description: string | null;
  type: AgentMemoryType;
}

export interface AgentMemoryFile {
  name: string;
  size: number;
  modified_at: string;
  frontmatter: AgentMemoryFrontmatter | null;
  links?: string[];
}

export interface AgentMemoryIndexStats {
  exists: boolean;
  filename?: string;
  line_count: number;
  byte_size: number;
  over_limit: boolean;
}

export interface AgentMemoryLogStats {
  exists: boolean;
  filename: string;
  line_count: number;
  byte_size: number;
  modified_at: string | null;
}

export interface AgentMemoryOverview {
  path: string;
  index: AgentMemoryIndexStats;
  log?: AgentMemoryLogStats;
  files: AgentMemoryFile[];
}

export interface AgentMemorySearchHit {
  filename: string;
  title: string;
  description: string | null;
  memory_type: AgentMemoryType | null;
  score: number;
  line: number;
  snippet: string;
  links: string[];
  modified_at: string;
}

export interface AgentMemorySearchResponse {
  query: string;
  hits: AgentMemorySearchHit[];
  indexed_files: number;
  rebuilt: boolean;
}

export type AgentMemoryScope = { level: "user" } | { level: "project"; projectName: string };
