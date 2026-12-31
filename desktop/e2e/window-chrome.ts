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
    const { x, y, height, right } = bar.getBoundingClientRect();
    const css = getComputedStyle(bar);
    const overlay = (
      navigator as Navigator & {
        windowControlsOverlay?: { getTitlebarAreaRect(): DOMRect };
      }
    ).windowControlsOverlay?.getTitlebarAreaRect();
    const root = document.getElementById("app-root")!;
    const before = getComputedStyle(root, "::before");
    const controls = Array.from(bar.querySelectorAll("a,button,input")).filter(
      (el) => el.getClientRects().length,
    );
    return {
      x,
      y,
      height,
      glass: bar.classList.contains("glass-surface"),
      background: css.backgroundColor,
      border: css.borderWidth,
      radius: css.borderRadius,
      shadow: css.boxShadow,
      captionStart: overlay?.width ? overlay.right : window.innerWidth - 138,
      paddingLeft: parseFloat(css.paddingLeft),
      rightGap: window.innerWidth - right,
      paddingRight: parseFloat(css.paddingRight),
      controlCount: controls.length,
      lastControl: Math.max(
        ...controls.map((el) => el.getBoundingClientRect().right),
      ),
      controlsClickable: controls.every(
        (el) =>
          getComputedStyle(el).getPropertyValue("app-region") === "no-drag",
      ),
      placeholder: before.content,
      placeholderHeight: parseFloat(before.height) || 0,
      pageOverflow: document.documentElement.scrollHeight - window.innerHeight,
      overflow: root.scrollHeight - root.clientHeight,
      width: window.innerWidth,
    };
  });
  console.log(header.toString(), JSON.stringify(layout));
  const remote = await page.evaluate(
    () => window.arcreelDesktop.mode === "remote",
  );
  expect(layout.controlCount).toBeGreaterThan(0);
  expect(layout).toMatchObject({
    placeholder: "none",
    placeholderHeight: 0,
    pageOverflow: 0,
    overflow: 0,
    controlsClickable: true,
    x: 0,
    y: 0,
    height: 50,
    glass: false,
    background: "rgba(0, 0, 0, 0)",
    border: "0px",
    radius: "0px",
    shadow: "none",
    rightGap: 0,
  });
  if (remote) {
    const host = page
      .context()
      .pages()
      .find((p) => p.url().includes("/renderer/workspace.html"));
    const width = await host!.evaluate(() => window.innerWidth);
    expect(layout.paddingLeft).toBeGreaterThanOrEqual(
      width + (process.platform === "win32" ? 12 : 92),
    );
  } else
    expect(layout.paddingLeft).toBe(process.platform === "win32" ? 16 : 92);
  if (process.platform === "win32") {
    expect(layout.paddingRight).toBeGreaterThanOrEqual(154);
    expect(layout.captionStart - layout.lastControl).toBeGreaterThanOrEqual(14);
    expect(layout.lastControl).toBeLessThanOrEqual(
      layout.width - layout.paddingRight,
    );
  } else {
    expect(layout.paddingRight).toBe(16);
  }
}
