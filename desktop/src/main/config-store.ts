import {
  readFileSync,
  renameSync,
  writeFileSync,
  unlinkSync,
  statSync,
} from "node:fs";
import { join, isAbsolute } from "node:path";
import { randomUUID } from "node:crypto";

const uuidV4 =
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

interface Config {
  instanceId?: string;
  dataDir?: string;
  keepAwakeEnabled?: boolean;
}

export class ConfigStore {
  private file: string;
  private config: Config = {};

  constructor(profile: string) {
    this.file = join(profile, "desktop-config.json");
    try {
      const saved: Config = JSON.parse(readFileSync(this.file, "utf8"));
      if (typeof saved.instanceId === "string" && uuidV4.test(saved.instanceId))
        this.config.instanceId = saved.instanceId;
      if (typeof saved.dataDir === "string" && isAbsolute(saved.dataDir))
        this.config.dataDir = saved.dataDir;
      if (typeof saved.keepAwakeEnabled === "boolean")
        this.config.keepAwakeEnabled = saved.keepAwakeEnabled;
    } catch {
      /* New profile or unreadable config. */
    }
  }

  ensureInstanceId(): string {
    if (this.config.instanceId) return this.config.instanceId;
    const id = randomUUID();
    this.setInstanceId(id);
    return id;
  }

  setInstanceId(id: string): void {
    if (!uuidV4.test(id) || id === this.config.instanceId) return;
    try {
      this.save({ instanceId: id });
    } catch {
      this.config.instanceId = id;
    }
  }

  get dataDir() {
    return this.config.dataDir;
  }
  get keepAwakeEnabled() {
    return this.config.keepAwakeEnabled ?? true;
  }

  private save(patch: Config) {
    const next = { ...this.config, ...patch };
    const temp = this.file + "." + randomUUID();
    writeFileSync(temp, JSON.stringify(next), { flag: "wx", mode: 0o600 });
    renameSync(temp, this.file);
    this.config = next;
  }
  setKeepAwakeEnabled(enabled: boolean) {
    if (typeof enabled !== "boolean") throw Error("Invalid setting");
    this.save({ keepAwakeEnabled: enabled });
  }
  changeDataDir(dataDir: string) {
    if (!isAbsolute(dataDir) || !statSync(dataDir).isDirectory())
      throw Error("Invalid data directory");
    const probe = join(dataDir, ".arcreel-" + randomUUID());
    writeFileSync(probe, "probe", { flag: "wx" });
    unlinkSync(probe);
    this.save({ dataDir });
  }
}
