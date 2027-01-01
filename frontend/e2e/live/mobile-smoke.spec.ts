import type { Page } from "@playwright/test";
import { seedEditProject } from "./edit-project.ts";
import { buildSilentWavBuffer } from "./wav.ts";
import { expect, test } from "./live-fixture.ts";
import { post } from "./request.ts";

test.use({
  viewport: { width: 390, height: 844 },
  hasTouch: true,
  isMobile: true,
});

async function assertCleanMobileFrame(page: Page, expectFullStage = false) {
  const result = await page.evaluate(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const overflow = Math.max(0, document.documentElement.scrollWidth - vw, document.body.scrollWidth - vw);
    const stage = document.querySelector('[data-testid="studio-stage"]');
    const stageWidth = stage ? Math.round(stage.getBoundingClientRect().width) : null;
    const clipped: string[] = [];
    for (const sel of [
      '[data-testid="studio-agent"]',
      '[data-testid="studio-inspector"]',
      '[data-testid="studio-sidebar-sheet"]',
      '[data-testid="studio-bin-sheet"]',
      '[data-slot="dialog-content"]',
      '[data-slot="popover-content"]',
    ]) {
      for (const el of document.querySelectorAll(sel)) {
        const style = getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0) continue;
        if (el.hasAttribute("inert") || el.getAttribute("aria-hidden") === "true" || el.hasAttribute("data-closed")) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        if (r.right > vw + 2 || r.left < -2 || r.bottom > vh + 2 || r.top < -2) clipped.push(sel);
      }
    }
    return { overflow, stageWidth, clipped };
  });
  expect(result.overflow).toBe(0);
  expect(result.clipped).toEqual([]);
  if (expectFullStage) expect(result.stageWidth).toBe(390);
}

function musicFile() {
  const buffer = buildSilentWavBuffer(1000, 8000);
  return { name: "mobile-tone.wav", mimeType: "audio/wav", buffer };
}

test("手机端核心路径零溢出、舞台全宽且浮层互斥", async ({ page, request }) => {
  await post(request, "/api/v1/onboarding/seen", {});
  const { name: projectName } = await post<{ name: string }>(request, "/api/v1/onboarding/sample-project", {});
  expect(projectName).toMatch(/\S/);

  await page.goto("/app/studio");
  await expect(page.getByTestId("mobile-global-nav")).toBeVisible();
  await assertCleanMobileFrame(page);

  await page.getByTestId("mobile-global-nav").locator('a[href="/app/assets"]').tap();
  await expect(page.locator("button.mat-composer")).toBeVisible();
  await assertCleanMobileFrame(page);

  await page.getByTestId("mobile-global-nav").locator('a[href="/app/settings"]').tap();
  await expect(page.locator('nav a[href*="section=providers"]').first()).toBeVisible();
  await assertCleanMobileFrame(page);

  await page.goto(`/app/studio/${encodeURIComponent(projectName)}/episodes/1/script`);
  await expect(page.getByTestId("mobile-studio-dock")).toBeVisible();
  await expect(page.locator(".sb-card").first()).toBeVisible();
  await assertCleanMobileFrame(page, true);

  const panels = [
    { trigger: "mobile-inspector-trigger", panel: "studio-inspector" },
    { trigger: "mobile-agent-trigger", panel: "studio-agent" },
    { trigger: "mobile-sidebar-trigger", panel: "studio-sidebar-sheet" },
  ];
  for (const { trigger, panel } of panels) {
    await page.getByTestId(trigger).tap();
    await expect(page.getByTestId(panel)).toBeVisible();
    for (const other of panels) {
      if (other.panel !== panel) await expect(page.getByTestId(other.panel)).toBeHidden();
    }
    await assertCleanMobileFrame(page, true);
    await page.keyboard.press("Escape");
    await expect(page.getByTestId(panel)).toBeHidden();
  }

  await page.getByTestId("mobile-studio-dock").getByRole("button", { name: /分镜/ }).tap();
  await expect(page.getByTestId("shot-strip")).toBeVisible();
  await assertCleanMobileFrame(page, true);

  await page.getByTestId("mobile-studio-dock").getByRole("button", { name: /剪辑/ }).tap();
  await expect(page.getByTestId("edit-tracks")).toBeVisible();
  await assertCleanMobileFrame(page, true);
});

test("手机端剪辑上传音频后切到资产，点击通知自动回到剪辑并展开素材抽屉", async ({ page, request }) => {
  const name = "live-mobile-edit-music-return";
  const { project, created } = await seedEditProject(request, name);

  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}`);
  await expect(page.getByTestId("mobile-bin-trigger")).toBeVisible();

  const release = Promise.withResolvers<void>();
  await page.route(`**${project}/materials/upload`, async (route) => {
    await release.promise;
    await route.continue();
  });

  await page.getByTestId("mobile-bin-trigger").tap();
  const binSheet = page.getByTestId("studio-bin-sheet");
  await expect(binSheet).toBeVisible();
  await binSheet.getByRole("button", { name: "项目素材" }).tap();
  const chooser = page.waitForEvent("filechooser");
  await binSheet.getByRole("button", { name: "上传素材" }).tap();
  await (await chooser).setFiles(musicFile());
  await page.keyboard.press("Escape");

  await page.getByTestId("mobile-sidebar-trigger").tap();
  await page.getByTestId("studio-sidebar-sheet").getByRole("button", { name: "项目资产" }).tap();
  await expect(page.getByTestId("studio-bin-sheet")).toHaveCount(0);

  release.resolve();
  await page.getByRole("button", { name: "项目素材", exact: true }).tap();
  await expect(page.getByTestId("studio-bin-sheet")).toBeVisible();
  await expect(page.getByRole("button", { name: /把 mobile-tone 剪入时间线/ })).toBeVisible();
});
