import { expect, type Page } from "@playwright/test";

export async function expectSingleHeader(page: Page, studio = false) {
  const marker = page.locator('[data-desktop-chrome="1"]');
  await expect(marker).toHaveCount(1);
  await expect(marker).toBeHidden();
  await expect(page.locator("header[data-desktop-chrome]")).toHaveCount(0);
  await expect(page.locator("header[data-desktop-drag]")).toHaveCount(1);
  const header = page.getByTestId(studio ? "studio-topbar" : "lobby-topbar");
  await expect(header).toBeVisible();
  await expect(header).toHaveCSS("app-region", "drag");
  const layout = await header.evaluate((bar) => {
    const { y, height, right } = bar.getBoundingClientRect();
    const root = document.getElementById("app-root")!;
    const before = getComputedStyle(root, "::before");
    const controls = Array.from(bar.querySelectorAll("a,button,input")).filter(
      (el) => el.getClientRects().length,
    );
    return {
      y,
      height,
      rightGap: window.innerWidth - right,
      paddingRight: parseFloat(getComputedStyle(bar).paddingRight),
      lastControl: Math.max(...controls.map((el) => el.getBoundingClientRect().right)),
      controlsClickable: controls.every(
        (el) => getComputedStyle(el).getPropertyValue("app-region") === "no-drag",
      ),
      placeholder: before.content,
      placeholderHeight: parseFloat(before.height) || 0,
      pageOverflow: document.documentElement.scrollHeight - window.innerHeight,
      overflow: root.scrollHeight - root.clientHeight,
      width: window.innerWidth,
    };
  });
  console.log(header.toString(), JSON.stringify(layout));
  expect(layout).toMatchObject({
    placeholder: "none",
    placeholderHeight: 0,
    pageOverflow: 0,
    overflow: 0,
    controlsClickable: true,
    height: process.platform === "darwin" ? 52 : 48,
  });
  expect(layout.y).toBeGreaterThanOrEqual(0);
  expect(layout.y).toBeLessThanOrEqual(12);
  if (process.platform === "win32") {
    expect(layout).toMatchObject({ y: 0, rightGap: 0 });
    expect(layout.paddingRight).toBeGreaterThanOrEqual(12);
    expect(layout.lastControl).toBeLessThanOrEqual(layout.width - layout.paddingRight);
  } else if (!studio) {
    await expect(header).toHaveCSS("padding-left", "76px");
  }
}
