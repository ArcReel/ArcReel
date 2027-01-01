import { recordVideo, transcodeRecording } from "./recording";
import { seed, exportDraft } from "./draft";
import { expectSingleHeader } from "./window-chrome";
import { _electron, test, expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { unzipSync } from "fflate";
import axe from "axe-core";

declare global {
  interface Window {
    axe: typeof axe;
  }
}

const output =
  process.platform === "win32"
    ? join(tmpdir(), "arcreel-phase3-e2e")
    : "/tmp/arcreel-phase3-e2e";
mkdirSync(output, { recursive: true });
test.setTimeout(180000);

async function capture(page: Page, name: string, windowId?: string) {
  if (recordVideo || windowId) await page.waitForTimeout(800);
  const studio = name.startsWith("phase3-workbench") || name === "phase3-jianying";
  await expectSingleHeader(page, studio);
  if (studio) {
    const sidebar = page.getByTestId("studio-sidebar");
    const rail = name.endsWith("-rail");
    await expect(sidebar).toHaveCSS("width", rail ? "64px" : "224px");
    const box = await sidebar.boundingBox();
    const stage = await page.getByTestId("studio-stage").boundingBox();
    console.log(name, "sidebar", box, "stage", stage);
    expect(stage?.y).toBe(50);
    expect(box).toMatchObject({
      width: rail ? 64 : 224,
      x: 8,
      y: 50,
    });
    for (const control of [page.locator("header .sg-seg"), page.getByTestId("studio-next-step")]) {
      expect(await control.boundingBox()).toMatchObject({ y: 8, height: 34 });
    }
  }
  if (name === "phase3-light") await page.addScriptTag({ content: axe.source });
  // Settings is visible while fading in. Measure contrast only at the final opacity.
  await page.waitForFunction(() =>
    document.getAnimations().every(
      (animation) =>
        !(animation instanceof CSSTransition) ||
        animation.transitionProperty !== "opacity" ||
        animation.playState === "finished",
    ),
  );
  const violations = await page.evaluate(
    async (settings) => {
      const { violations } = await window.axe.run(
        settings ? "header[data-desktop-drag], main" : "header[data-desktop-drag]",
        {
          runOnly: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"],
        },
      );
      return violations.map((v) => [
        v.id,
        v.nodes.map((n) => n.failureSummary),
      ]);
    },
    name.startsWith("phase3-settings") || name === "phase3-about",
  );
  expect(violations).toEqual([]);
  const path = join(output, name + ".png");
  if (windowId) {
    // Only the native window capture includes macOS traffic lights.
    execFileSync("/usr/sbin/screencapture", ["-x", "-o", "-l", windowId, path]);
  } else {
    await page.screenshot({ path, animations: "disabled" });
  }
}

test("React chrome, native theme, storage, agent, updates and draft installation", async () => {
  const root = mkdtempSync(join(tmpdir(), "ArcReelDesktop-"));
  const data = join(root, "工作室");
  const drafts = join(root, "Drafts");
  mkdirSync(drafts);
  const env: Record<string, string> = {
    ...(process.env as Record<string, string>),
    ARCREEL_DESKTOP_USER_DATA_DIR: join(root, "profile"),
    ARCREEL_DATA_DIR: data,
    ARCREEL_DESKTOP_ALLOW_MULTI_INSTANCE: "1",
    ARCREEL_DESKTOP_PREFERRED_PORT: "0",
    ARCREEL_DESKTOP_TEST_UPDATE: "ready",
  };
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await _electron.launch({
    args: ["."],
    env,
    recordVideo: recordVideo ? { dir: root, size: { width: 1400, height: 900 } } : undefined,
  });
  const page = await app.firstWindow();
  page.setDefaultTimeout(12000);
  page.on("pageerror", (err) => console.error(err.message));
  const video = page.video();
  const go = async (path: string) =>
    page.evaluate((next) => {
      window.history.pushState(null, "", next);
      window.dispatchEvent(new PopStateEvent("popstate"));
    }, path);
  try {
    await page.waitForURL(/^arcreel-app:\/\/local\//, {
      timeout: 100000,
      waitUntil: "domcontentloaded",
    });
    let windowId: string | undefined;
    if (process.platform === "darwin") {
      const win = await app.browserWindow(page);
      expect(await win.evaluate((w) => w.getWindowButtonPosition())).toEqual({
        x: 18,
        y: 19,
      });
      if (process.env.ARCREEL_DESKTOP_NATIVE_SCREENSHOTS === "1") {
        await app.evaluate(({ app }) => app.focus({ steal: true }));
        const source = await win.evaluate((w) => w.getMediaSourceId());
        windowId = /^window:(\d+):/.exec(source)?.[1];
        expect(windowId).toBeTruthy();
      }
    }
    const snapshot = (name: string) => capture(page, name, windowId);
    const { origin, timeline } = await seed(page, data, await page.evaluate(() => window.arcreelDesktop.target.loopbackUrl!));
    await page.evaluate(() => {
      localStorage.setItem("i18nextLng", "zh");
      localStorage.setItem("arcreel_theme", "light");
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.getByText("雨停了", { exact: true }).first()).toBeVisible(
      { timeout: 15000 },
    );
    await snapshot("phase3-light");
    await expect
      .poll(() => app.evaluate(({ nativeTheme }) => nativeTheme.themeSource))
      .toBe("light");
    await page.getByTestId("lobby-topbar").locator('a[href="/app/assets"]').click();
    await expect(page).toHaveURL(/\/app\/assets$/);
    await expectSingleHeader(page);
    const workbench = "/app/studio/phase3/episodes/1/edit?tl=" + timeline;
    const button = page.locator('[data-studio-mount="export"] button');
    await go(workbench);
    await expect(button).toBeEnabled({ timeout: 12000 });
    await snapshot("phase3-workbench-light");
    await go("/app/settings?section=general");
    const awake = page.getByRole("switch", { name: "任务期间保持唤醒" });
    await expect(awake).toBeChecked();
    await expect(page.getByText(/AUTH_ENABLED/)).toHaveCount(0);
    await awake.click();
    await expect(awake).not.toBeChecked();
    await awake.click();
    await expect(awake).toBeChecked();
    await snapshot("phase3-settings-general");
    await page.getByText("深色", { exact: true }).click();
    await expect
      .poll(() => app.evaluate(({ nativeTheme }) => nativeTheme.themeSource))
      .toBe("dark");
    await go("/app/studio");
    await expect(page.getByText("雨停了", { exact: true }).first()).toBeVisible();
    await snapshot("phase3-dark");
    await go("/app/settings?section=storage");
    await expect(page.getByText(data)).toBeVisible();
    await expect(page.getByText(/可用空间 .* GiB/)).toBeVisible();
    await snapshot("phase3-settings-storage");
    await go("/app/settings?section=diagnostics");
    await expect(page.getByText("打开日志目录")).toBeVisible();
    const saved = join(root, "logs.zip");
    await app.evaluate(({ dialog }, filePath) => {
      Object.assign(dialog, {
        showSaveDialog: async () => ({ canceled: false, filePath }),
      });
    }, saved);
    await page.getByText("导出合并诊断包").click();
    await expect(page.getByText(saved)).toBeVisible();
    const bundle = unzipSync(readFileSync(saved));
    expect(Object.keys(bundle)).toEqual(
      expect.arrayContaining([
        "diagnostics.txt",
        "desktop-diagnostics.txt",
        "desktop.log",
      ]),
    );
    await go("/app/settings?section=external-agent");
    await expect(page.locator("code").first()).toContainText(
      origin + "/agent-installation-guide.md",
    );
    await page.getByText("手动配置", { exact: true }).click();
    await expect(page.locator("code").first()).toHaveText(origin + "/mcp");
    await snapshot("phase3-external-agent");
    await page.getByTestId("desktop-update").click();
    await expect(page.getByText("重启并更新")).toBeVisible();
    await expect(page.getByText(/引擎版本/)).toBeVisible();
    await snapshot("phase3-about");
    for (const path of ["/login", "/missing-page"]) {
      await go(path);
      const strip = page.locator("main > [data-desktop-drag]");
      await expect(strip).toHaveCSS("position", "fixed");
      await expect(strip).toHaveCSS("app-region", "drag");
      await expect(page.locator("header[data-desktop-drag]")).toHaveCount(0);
    }
    await go(workbench);
    await expect(button).toBeEnabled({ timeout: 12000 });
    await snapshot("phase3-workbench");
    await page.getByRole("button", { name: "收起侧栏" }).click();
    await snapshot("phase3-workbench-rail");
    await page.getByRole("button", { name: "展开侧栏" }).click();
    await exportDraft(page, app, drafts);
    await snapshot("phase3-jianying");
    if (recordVideo) await page.waitForTimeout(1000);
  } catch (error) {
    console.error((await page.locator("body").innerText()).slice(-1000));
    throw error;
  } finally {
    await app.close();
    try {
      if (video) transcodeRecording([await video.path()], join(output, "phase3-ui-integration.mp4"));
    } finally {
      rmSync(root, { recursive: true, force: true, maxRetries: 5 });
    }
  }
});
