import type { AppUpdater } from "electron-updater";
import type { DesktopUpdateState } from "../shared/desktop-bridge";

export class DesktopUpdater {
  state: DesktopUpdateState;
  constructor(
    private publish: (state: DesktopUpdateState) => void,
    private driver?: AppUpdater,
    fixture?: string,
  ) {
    this.state = { status: driver ? "idle" : "unavailable" };
    if (!driver) {
      if (
        fixture === "available" ||
        fixture === "downloading" ||
        fixture === "ready"
      )
        this.state = {
          status: fixture,
          version: "1.0.1",
          progress: fixture === "downloading" ? 47 : undefined,
          releaseNotes: "ArcReel 1.0.1",
        };
      return;
    }
    driver.autoDownload = true;
    driver.autoInstallOnAppQuit = false;
    driver.autoRunAppAfterInstall = true;
    driver.on("checking-for-update", () => this.set({ status: "checking" }));
    driver.on("update-not-available", () => this.set({ status: "idle" }));
    for (const event of ["update-available", "update-downloaded"] as const) {
      driver.on(
        event,
        ({
          version,
          releaseNotes,
        }: {
          version: string;
          releaseNotes?: string | Array<{ note: string | null }> | null;
        }) =>
          this.set({
            status: event === "update-available" ? "available" : "ready",
            version,
            releaseNotes: Array.isArray(releaseNotes)
              ? releaseNotes.map((n) => n.note).join("\n")
              : (releaseNotes ?? undefined),
          }),
      );
    }
    driver.on("download-progress", ({ percent }) => {
      if (
        this.state.status === "available" ||
        this.state.status === "downloading"
      )
        this.set({
          ...this.state,
          status: "downloading",
          progress: Math.round(percent),
        });
    });
    driver.on("error", this.fail);
  }
  private set(state: DesktopUpdateState) {
    this.state = state;
    this.publish(state);
  }
  private fail = (error: unknown) =>
    this.set({ status: "error", error: String(error) });
  async check() {
    if (!this.driver || !["idle", "error"].includes(this.state.status)) return;
    try {
      await this.driver.checkForUpdates();
    } catch (error) {
      this.fail(error);
    }
  }
  private installing = false;
  async restart(busy: boolean, stop: () => Promise<void>) {
    if (busy) return { blockedByActiveTasks: true };
    if (this.installing || !this.driver || this.state.status !== "ready")
      return { blockedByActiveTasks: false };
    this.installing = true;
    try {
      await stop();
      this.driver.quitAndInstall(false, true);
    } catch (error) {
      this.installing = false;
      throw error;
    }
    return { blockedByActiveTasks: false };
  }
}
