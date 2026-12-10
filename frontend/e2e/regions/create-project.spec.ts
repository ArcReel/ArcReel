import type { Locator, Page } from "@playwright/test";
import { waitForEntrance } from "../support/region-helpers.ts";
import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect } from "../support/test.ts";


const LOBBY = "/app/projects";

const LONG_TITLE = "重生之皇后威武：一部关于宫廷权谋、家族兴衰与命运抗争的超长篇古装剧情改编作品（第一季）";


async function lobbyReady(page: Page) {
  await page.getByRole("button", { name: "新建项目" }).first().waitFor();
}

function wizard(page: Page): Locator {
  return page.getByRole("dialog", { name: "新建项目" });
}



async function openWizard(page: Page) {
  await page.getByRole("button", { name: "新建项目" }).first().click();
  await waitForEntrance(wizard(page));
}

async function fillBasics(page: Page, { mode = "旁白/解说", route = "分镜图生视频" } = {}) {
  const dialog = wizard(page);
  await dialog.getByRole("textbox", { name: "项目标题" }).fill(LONG_TITLE);
  await dialog.getByRole("radio", { name: new RegExp(mode) }).check({ force: true });
  await dialog.getByRole("radio", { name: new RegExp(route) }).check({ force: true });
}

function nextButton(page: Page) {
  return wizard(page).getByRole("button", { name: /^(下一步|创建项目)$/ });
}

async function goNext(page: Page) {
  await nextButton(page).click();
}


async function expectBodyScrollsToEnd(page: Page, last: Locator) {
  await last.scrollIntoViewIfNeeded();
  await expect(last).toBeInViewport();
  await expect(wizard(page).getByRole("heading", { name: "新建项目" })).toBeInViewport({ ratio: 1 });
  await expect(nextButton(page)).toBeInViewport({ ratio: 1 });
}

async function scrollBodyToTop(page: Page) {
  await wizard(page)
    .locator('[data-slot="dialog-body"]')
    .evaluate((el) => el.scrollTo({ top: 0 }));
}

defineRegionScenarios("新建项目向导", [
  {
    name: "第一步未填写时列出缺少的必填项，正文可滚到生成方式",
    a11y: true,
    path: LOBBY,
    ready: lobbyReady,
    act: async (page) => {
      await openWizard(page);
      const dialog = wizard(page);
      await expect(nextButton(page)).toBeDisabled();
      await expect(dialog.getByText("还需要：项目标题、创作类型、生成方式")).toBeVisible();
      await expectBodyScrollsToEnd(page, dialog.getByRole("radio", { name: /参考生视频/ }).locator(".."));
      await scrollBodyToTop(page);
    },
  },
  {
    name: "切换步骤时外框与底部按钮不移动，进入新步骤从顶部开始",
    path: LOBBY,
    ready: lobbyReady,
    act: async (page) => {
      await openWizard(page);
      await fillBasics(page);
      const dialog = wizard(page);
      const frame = await dialog.boundingBox();
      const cancel = await dialog.getByRole("button", { name: "取消" }).boundingBox();
      const next = await nextButton(page).boundingBox();
      await dialog.getByRole("switch", { name: "多宫格分镜" }).scrollIntoViewIfNeeded();

      for (const step of ["风格与节奏"]) {
        await goNext(page);
        await expect(dialog.getByRole("listitem").filter({ hasText: step })).toHaveAttribute("aria-current", "step");
        expect(await dialog.boundingBox()).toEqual(frame);
        expect(await dialog.getByRole("button", { name: "取消" }).boundingBox()).toEqual(cancel);
        const box = await nextButton(page).boundingBox();
        expect(box && next).toBeTruthy();
        expect(box!.x + box!.width).toBeCloseTo(next!.x + next!.width, 0);
        expect(box!.y).toBeCloseTo(next!.y, 0);
        const scrollTop = await dialog.locator('[data-slot="dialog-body"]').evaluate((el) => el.scrollTop);
        expect(scrollTop).toBe(0);
      }
    },
  },
  {
    name: "广告项目自定义作品总时长无效时说明需要修正的字段，点创建定位到该字段",
    path: LOBBY,
    ready: lobbyReady,
    act: async (page) => {
      await openWizard(page);
      await fillBasics(page, { mode: "广告/短片" });
      await goNext(page);
      const dialog = wizard(page);
      await dialog.getByRole("radio", { name: "自定义" }).check({ force: true });
      await expect(dialog.getByText("请修正：作品总时长")).toBeVisible();
      await nextButton(page).click();
      await expect(dialog.getByRole("spinbutton", { name: "自定义作品总时长（秒）" })).toBeFocused();
      await expect(wizard(page)).toBeVisible();
    },
  },
  {
    name: "自定义风格上传后往返步骤，参考图预览仍有效",
    path: LOBBY,
    ready: lobbyReady,
    act: async (page) => {
      await openWizard(page);
      await fillBasics(page);
      await goNext(page);
      const dialog = wizard(page);
      await dialog.getByRole("tab", { name: /自定义/ }).click();
      await dialog.locator('input[type="file"]').setInputFiles({
        name: "reference.png", mimeType: "image/png",
        buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a4X0AAAAASUVORK5CYII=", "base64"),
      });
      const preview = dialog.getByRole("img", { name: "上传风格参考图" });
      await expect(preview).toBeVisible();
      await dialog.getByRole("button", { name: "上一步" }).click();
      await goNext(page);
      await expect(preview).toBeVisible();
      await expect.poll(() => preview.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
      await waitForEntrance(dialog);
    },
  },
], { spec: "create-project.spec.ts" });
