import type { SkillInfo, MarketInstallationState, MarketSubmissionDiagnostic } from "@/types";
import { downloadBlob } from "@/utils/download";
import { API_BASE, apiTransport, throwIfNotOk, withAuth } from "./transport";
import i18n from "@/i18n";

export type SkillScope = "builtin" | "global" | "project" | "unmanaged";
export interface SkillFile {
  path: string;
  size: number;
  sha256: string;
  content?: string | null;
}

export interface SkillShareFields {
  title: string;
  description: string;
  author: string;
  github_username: string;
}

export interface SkillPreview {
  icon?: string | null;
  name: string;
  content: string;
  files: SkillFile[];
  has_scripts: boolean;
  computed_hash: string;
  author?: string;
}

export type ManagedSkill = SkillInfo & SkillPreview & {
  scope: SkillScope;
  source?: string;
  ref?: string;
  enabled: boolean;
  effective: boolean;
  global_disabled: boolean;
  projection_modified: boolean;
  market_state?: MarketInstallationState;
};

export type SkillChange = {
  action: "toggle" | "edit" | "remove" | "reset" | "install" | "promote" | "fork";
  new_name?: string;
  title?: string;
  scope: SkillScope;
  name?: string;
  enabled?: boolean;
  content?: string;
};

const base = (project?: string) => project ? `/projects/${encodeURIComponent(project)}/agent-skills` : "/agent/skills";

function packageForm(source: string | File) {
  const body = new FormData();
  if (typeof source === "string") body.append("source", source);
  else body.append("file", source);
  return body;
}

export const skillsApi = {
  list(project?: string, signal?: AbortSignal) {
    return apiTransport.request<{ skills: ManagedSkill[] }>(base(project), { signal });
  },
  change(project: string | undefined, change: SkillChange, confirm: boolean) {
    return apiTransport.request(base(project), {
      method: "POST", body: JSON.stringify({ ...change, confirm_overwrite: confirm }),
    });
  },
  search(q: string) {
    return apiTransport.request<{ skills: { name: string; source: string }[] }>(
      `${base()}/search?q=${encodeURIComponent(q)}`,
    );
  },
  preview(source: string | File) {
    return apiTransport.request<{ skills: SkillPreview[] }>(`${base()}/preview`, {
      method: "POST", headers: {}, body: packageForm(source),
    });
  },
  install(project: string | undefined, source: string | File, selected: SkillPreview[], confirm: boolean) {
    const body = packageForm(source);
    body.append("selection", JSON.stringify(Object.fromEntries(selected.map(item => [item.name, item.computed_hash]))));
    body.append("confirm_overwrite", String(confirm));
    return apiTransport.request(`${base(project)}/install`, { method: "POST", headers: {}, body });
  },
  checkShare(project: string | undefined, name: string, fields: SkillShareFields, signal: AbortSignal) {
    return apiTransport.request<{ diagnostics: MarketSubmissionDiagnostic[]; digest?: string; files?: string[]; total_bytes?: number }>(
      "/market/submissions/skills/check", { method: "POST", body: JSON.stringify({ project, name, ...fields }), signal },
    );
  },
  submitShare(project: string | undefined, name: string, digest: string, fields: SkillShareFields) {
    return apiTransport.request<{ pr_url: string }>("/market/submissions/skills", {
      method: "POST", body: JSON.stringify({ project, name, digest, ...fields }),
    });
  },
  async exportShare(project: string | undefined, name: string, digest: string, fields: SkillShareFields) {
    const response = await fetch(`${API_BASE}/market/submissions/skills/export`, withAuth({
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ project, name, digest, ...fields }),
    }));
    await throwIfNotOk(response, i18n.t("errors:request_failed"));
    downloadBlob(await response.blob(), `${name}-market.zip`);
  },
  async download(project: string | undefined, skill: ManagedSkill) {
    const response = await fetch(`${API_BASE}${base(project)}/${skill.scope}/${encodeURIComponent(skill.name)}/export`, withAuth());
    await throwIfNotOk(response, i18n.t("errors:request_failed"));
    downloadBlob(await response.blob(), `${skill.name}.zip`);
  },
};
