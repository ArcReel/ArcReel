import { expectSingleHeader } from "./window-chrome";
import { _electron, test, expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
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
const python = resolve(
  "..",
  ".venv",
  process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);
mkdirSync(output, { recursive: true });
test.setTimeout(180000);

async function capture(page: Page, name: string, windowId?: string) {
  await page.waitForTimeout(800);
  const studio = name.startsWith("phase3-workbench") || name === "phase3-jianying";
  await expectSingleHeader(page, studio);
  if (studio) {
    const sidebar = page.getByTestId("studio-sidebar");
    const rail = name.endsWith("-rail");
    const box = await sidebar.boundingBox();
    const stage = await page.getByTestId("studio-stage").boundingBox();
    console.log(name, "sidebar", box, "stage", stage);
    expect(stage?.y).toBe(44);
    expect(box).toMatchObject({
      width: rail ? 64 : 224,
      x: 8,
      y: process.platform === "darwin" && rail ? stage!.y : 8,
    });
    if (process.platform === "darwin") {
      const back = await sidebar.locator("a").first().boundingBox();
      expect(back!.y).toBeGreaterThanOrEqual(44);
      if (rail) {
        const strip = page.locator('[data-testid="studio-shell"] > [data-desktop-drag]');
        await expect(strip).toHaveCSS("app-region", "drag");
        expect(await strip.boundingBox()).toEqual({ x: 0, y: 0, width: 80, height: 44 });
      }
    }
    for (const control of [page.locator("header .sg-seg"), page.getByTestId("studio-next-step")]) {
      expect(await control.boundingBox()).toMatchObject({ y: 5, height: 34 });
    }
  }
  if (name === "phase3-light") await page.addScriptTag({ content: axe.source });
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

async function seed(page: Page, data: string) {
  const origin = await page.evaluate(
    () => window.arcreelDesktop.target.loopbackUrl,
  );
  const project = "/api/v1/projects/phase3";
  async function post(path: string, body?: object) {
    const response = await page.request.post(origin + path, { data: body });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  }
  await post("/api/v1/onboarding/seen", {});
  await post("/api/v1/projects", {
    name: "phase3",
    title: "雨停了",
    content_mode: "narration",
    generation_mode: "storyboard",
  });
  await post(project + "/episodes", {
    title: "雨停了",
    source_text: "雨停了。",
  });
  await post(project + "/episodes/1/blank-script");
  const script = await (
    await page.request.get(origin + project + "/scripts/episode_1.json")
  ).json();
  await post(project + "/script-items", {
    script_file: "episode_1.json",
    base_revision: script.revision,
    novel_text: "雨停了。",
  });
  execFileSync(
    python,
    [
      "-c",
      [
        "import sys",
        "from pathlib import Path",
        "from tests.factories import install_uploaded_video",
        "install_uploaded_video(Path(sys.argv[1]), 'videos', 'E1S01', seconds=1)",
      ].join("\n"),
      join(data, "projects", "phase3"),
    ],
    {
      cwd: "..",
      env: {
        ...process.env,
        ARCREEL_DATA_DIR: data,
        PYTHON_DOTENV_DISABLED: "1",
      },
    },
  );
  const { timeline } = await post(project + "/episodes/1/edit-timelines", {
    from: "script",
    name: "初剪",
  });
  return { origin, timeline: timeline.id };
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
    recordVideo: { dir: root, size: { width: 1400, height: 900 } },
  });
  const page = await app.firstWindow();
  page.setDefaultTimeout(12000);
  page.on("pageerror", (err) => console.error(err.message));
  const video = page.video()!;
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
        x: 16,
        y: 16,
      });
      if (process.env.ARCREEL_DESKTOP_NATIVE_SCREENSHOTS === "1") {
        await app.evaluate(({ app }) => app.focus({ steal: true }));
        const source = await win.evaluate((w) => w.getMediaSourceId());
        windowId = /^window:(\d+):/.exec(source)?.[1];
        expect(windowId).toBeTruthy();
      }
    }
    const snapshot = (name: string) => capture(page, name, windowId);
    const { origin, timeline } = await seed(page, data);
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
    await snapshot("phase3-dark");
    await go("/app/settings?section=diagnostics");
    await expect(page.getByText(data)).toBeVisible();
    await expect(page.getByText(/可用空间 .* GiB/)).toBeVisible();
    await expect(page.getByText("打开日志目录")).toBeVisible();
    await snapshot("phase3-settings-storage");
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
    await button.click();
    await page.getByText("剪映草稿", { exact: true }).click();
    await app.evaluate(({ dialog }, dir) => {
      Object.assign(dialog, {
        showOpenDialog: async () => ({ canceled: false, filePaths: [dir] }),
      });
    }, drafts);
    await page.getByText("选择目录", { exact: true }).click();
    await expect(page.getByLabel("草稿目录路径")).toHaveValue(drafts);
    await page
      .getByRole("button", { name: "导出剪映草稿", exact: true })
      .click();
    await page
      .getByRole("button", { name: "写入剪映草稿目录" })
      .click({ timeout: 30000 });
    await expect(
      page.getByText(/在访达中显示|在资源管理器中显示/),
    ).toBeVisible();
    const installed = readdirSync(drafts);
    expect(installed).toHaveLength(1);
    expect(
      readFileSync(join(drafts, installed[0], "draft_info.json"), "utf8"),
    ).toContain("materials");
    await snapshot("phase3-jianying");
    await page.waitForTimeout(1000);
  } catch (error) {
    console.error((await page.locator("body").innerText()).slice(-1000));
    throw error;
  } finally {
    await app.close();
    try {
      const ffmpeg = execFileSync(
        python,
        ["-c", "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"],
        { encoding: "utf8" },
      ).trim();
      execFileSync(ffmpeg, [
        "-loglevel",
        "error",
        "-y",
        "-i",
        await video.path(),
        "-pix_fmt",
        "yuv420p",
        "-vcodec",
        "libx264",
        "-movflags",
        "+faststart",
        join(output, "phase3-ui-integration.mp4"),
      ]);
    } finally {
      rmSync(root, { recursive: true, force: true, maxRetries: 5 });
    }
  }
});
