import { randomUUID } from "node:crypto";
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { probeErrors, type SavedConnection } from "../shared/desktop-bridge";

export type ActiveTarget = { kind: "local" } | { kind: "remote"; id: string };
type Targets = { active: ActiveTarget; connections: SavedConnection[] };

export function normalizeRemoteUrl(raw: string) {
  const value = raw.trim();
  const url = URL.parse(value);
  if (
    !/^https?:\/\/[^/?#\\]/i.test(value) ||
    !url?.hostname ||
    url.username ||
    url.password ||
    /^[^:]+:\/\/[^/?#]*@/.test(value) ||
    value.includes("\\")
  ) {
    throw Error(probeErrors.invalid);
  }
  return url.origin + url.pathname.replace(/\/+$/, "");
}

export class TargetStore {
  private file: string;
  private state: Targets = { active: { kind: "local" }, connections: [] };

  constructor(profile: string) {
    this.file = join(profile, "targets.json");
    try {
      const { active, connections }: Targets = JSON.parse(
        readFileSync(this.file, "utf8"),
      );
      if (
        Array.isArray(connections) &&
        connections.every(
          (c) =>
            typeof c.id === "string" &&
            /^[a-f0-9]{8}-[a-f0-9]{3}$/.test(c.id) &&
            typeof c.label === "string" &&
            c.baseUrl === normalizeRemoteUrl(c.baseUrl),
        )
      ) {
        this.state.connections = connections;
        if (
          active.kind === "remote" &&
          connections.some((c) => c.id === active.id)
        )
          this.state.active = active;
      }
    } catch {
      // A missing or unreadable profile always starts locally.
    }
  }

  list() {
    return structuredClone(this.state.connections);
  }
  getActive() {
    return { ...this.state.active };
  }

  private save(active: ActiveTarget, connections = this.state.connections) {
    const temp = this.file + "." + randomUUID();
    writeFileSync(temp, JSON.stringify({ active, connections }), {
      flag: "wx",
      mode: 0o600,
    });
    renameSync(temp, this.file);
    this.state = { active, connections };
  }

  setLocal() {
    this.save({ kind: "local" });
  }

  upsertAndActivate(input: Omit<SavedConnection, "id">) {
    const baseUrl = normalizeRemoteUrl(input.baseUrl);
    const label = input.label.trim() || new URL(baseUrl).host;
    const connections = this.list();
    const existing = connections.find((c) => c.baseUrl === baseUrl);
    const id = existing?.id ?? randomUUID().slice(0, 12);
    if (existing) existing.label = label;
    else connections.push({ id, label, baseUrl });
    this.save({ kind: "remote", id }, connections);
    return { id, label, baseUrl };
  }

  updateUrl(id: string, nextBaseUrl: string) {
    const baseUrl = normalizeRemoteUrl(nextBaseUrl);
    const connections = this.list();
    const current = connections.find((c) => c.id === id);
    if (!current) throw Error("Unknown workspace");
    if (connections.some((c) => c.id !== id && c.baseUrl === baseUrl))
      throw Error("This address is already saved.");
    current.baseUrl = baseUrl;
    this.save(this.state.active, connections);
    return { ...current };
  }

  remove(id: string) {
    const { active, connections } = this.state;
    this.save(
      active.kind === "remote" && active.id === id ? { kind: "local" } : active,
      connections.filter((c) => c.id !== id),
    );
  }
}
