import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, type Locator, type Page } from "@playwright/test";
import { createShot, test } from "./director-fixture.ts";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });
test.setTimeout(60_000);
const pair = ["林晚", "顾辰"];
const button = (root: Locator | Page, name: string) => root.getByRole("button", { name, exact: true });
const trigger = (page: Page) => button(page, "3D 导演台");
const camera = (dialog: Locator) => dialog.getByRole("combobox", { name: "机位", exact: true });
const position = (dialog: Locator) => dialog.getByRole("spinbutton", { name: "位置（米） X", exact: true });
const hash = (image: Buffer) => createHash("sha256").update(image).digest("hex");

async function screenshot(page: Page, label: string) {
  await test.info().attach(`${label}.png`, { body: await page.screenshot(), contentType: "image/png" });
}

async function open(page: Page) {
  await trigger(page).click();
  const dialog = page.getByRole("dialog", { name: /^3D 导演台/ });
  await expect(button(dialog, "截取构图")).toBeEnabled({ timeout: 12_000 });
  return dialog;
}

async function close(dialog: Locator) {
  const page = dialog.page();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(trigger(page)).toBeFocused();
}

async function editX(dialog: Locator, value: string) {
  const x = position(dialog);
  await x.fill(value);
  await x.press("Enter");
  await expect(x).toHaveValue(value);
}

async function capture(dialog: Locator, count: number) {
  await button(dialog, "截取构图").click();
  const card = dialog.getByRole("article");
  await expect(card.getByText(`参考图 ${count + 1} 张`)).toBeVisible();
  await expect(button(card, "应用到分镜")).toBeEnabled();
  const data = await card.getByRole("img", { name: "候选构图" }).evaluate(async (img: HTMLImageElement) => {
    const blob = await (await fetch(img.src)).blob();
    return new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result as string);
      reader.readAsDataURL(blob);
    });
  });
  expect(data).toMatch(/^data:image\/png;base64,/);
  return Buffer.from(data.split(",")[1], "base64");
}

// Array references may be JPEG-compressed on the wire. Compare decoded
// content in each slot, including dimensions, against the original PNGs.
async function checkInputs(page: Page, images: Buffer[], expected: Buffer[]) {
  expect(images).toHaveLength(expected.length);
  for (const [i, image] of images.entries()) {
    const jpg = image[0] === 0xff;
    await test.info().attach(`wire-${i + 1}.${jpg ? "jpg" : "png"}`, {
      body: image, contentType: jpg ? "image/jpeg" : "image/png",
    });
    const error = await page.evaluate(async (urls) => {
      const pixels = await Promise.all(urls.map(async (url) => {
        const img = new Image();
        img.src = url;
        await img.decode();
        const canvas = document.createElement("canvas");
        canvas.width = img.width;
        canvas.height = img.height;
        const ctx = canvas.getContext("2d")!;
        ctx.drawImage(img, 0, 0);
        return ctx.getImageData(0, 0, img.width, img.height);
      }));
      const [a, b] = pixels;
      if (a.width !== b.width || a.height !== b.height) throw new Error("Reference dimensions changed");
      return a.data.reduce((sum, v, j) => sum + Math.abs(v - b.data[j]), 0) / a.data.length;
    }, [`data:image/${jpg ? "jpeg" : "png"};base64,${image.toString("base64")}`,
      `data:image/png;base64,${expected[i].toString("base64")}`]);
    expect(error, `mean pixel error for reference ${i + 1}`).toBeLessThan(2);
  }
}

// The lossless version must not contain the grey grid or a red transform axis.
async function checkFrame(page: Page, image: Buffer, lens: string, portrait: boolean) {
  await test.info().attach(`snapshot-${lens}.png`, { body: image, contentType: "image/png" });
  const frame = await page.evaluate(async (data) => {
    const img = new Image();
    img.src = `data:image/png;base64,${data}`;
    await img.decode();
    const canvas = document.createElement("canvas");
    const w = canvas.width = img.width;
    const h = canvas.height = img.height;
    const ctx = canvas.getContext("2d")!;
    ctx.drawImage(img, 0, 0);
    const pixels = ctx.getImageData(0, 0, w, h).data;
    const colors = { blue: 0, orange: 0, green: 0, axis: 0, darkGrey: 0 };
    let xBlue = 0;
    let xOrange = 0;
    for (let i = 0; i < pixels.length; i += 4) {
      const r = pixels[i], g = pixels[i + 1], b = pixels[i + 2];
      if (b > r + 60 && b > g + 60) { colors.blue++; xBlue += (i / 4) % w; }
      if (r > b + 60 && g > b + 45 && r > g + 15) { colors.orange++; xOrange += (i / 4) % w; }
      if (g > b + 40 && g > r + 40) colors.green++;
      if (r > 220 && g < 80 && b < 80) colors.axis++;
      if (r === g && g === b && r < 180) colors.darkGrey++;
    }
    return { w, h, ...colors, blueX: xBlue / colors.blue, orangeX: xOrange / colors.orange };
  }, image.toString("base64"));
  await test.info().attach("pixels.json", { body: JSON.stringify(frame), contentType: "application/json" });
  expect(frame).toMatchObject({ w: portrait ? 720 : 1280, h: portrait ? 1280 : 720, axis: 0, darkGrey: 0 });
  expect(frame.blue).toBeGreaterThan(500);
  expect(frame.orange).toBeGreaterThan(500);
  if (lens === "wide") expect(frame.blueX).toBeLessThan(frame.orangeX);
  if (portrait) expect(frame.green).toBeGreaterThan(500);
}

for (const [label, lens, names, ratio] of [
  ["dialogue", "wide", pair, "16:9"],
  ["over-shoulder", "shoulder-a", pair, "16:9"],
  ["trio", "wide", [...pair, "周宁"], "9:16"],
] as const) {
  test(`${label}: captured composition is the last real image input, never the output`, async ({ page, instance, calls }) => {
    const shot = await createShot(page, instance, [...names], ratio);
    const dialog = await open(page);
    await expect(dialog.getByRole("heading", { name: `片场对象 · ${names.length}` })).toBeVisible();
    await camera(dialog).selectOption(lens);
    const png = await capture(dialog, names.length);
    const cameraName = lens === "wide" ? "全景" : "越肩 A";
    const candidate = dialog.getByRole("article");
    await expect(candidate.getByText(`${cameraName} · ${ratio}`, { exact: true })).toBeVisible();
    await expect(candidate.getByText(`蓝色 · ${names[0]}`, { exact: true })).toBeVisible();
    await screenshot(page, "candidate");
    await button(dialog, "应用到分镜").click();
    await expect(dialog.getByRole("img", { name: "已应用构图" })).toBeVisible();
    await close(dialog);
    await page.reload();
    const applied = page.getByRole("img", { name: "已应用构图" });
    await expect(applied).toBeVisible();
    await expect(page.getByText(`${cameraName} · ${ratio}`, { exact: true })).toBeVisible();
    const snapshot = await shot.read("applied");
    expect(snapshot.applied).toMatchObject({ camera_id: lens, aspect_ratio: ratio, image_digest: hash(png) });
    expect(snapshot.applied?.mapping.map((entry) => entry.name)).toEqual(names);
    if (label === "trio") {
      const depths = snapshot.scene.objects.map((object) => object.position[2]);
      expect(new Set(depths).size).toBe(3);
    }
    expect(hash(readFileSync(join(shot.folder, `director/snapshots/${hash(png)}.png`)))).toBe(hash(png));
    await screenshot(page, "applied");
    expect(calls).toHaveLength(0);
    const [queued] = await Promise.all([
      page.waitForResponse((r) => r.request().method() === "POST" && r.url().includes("/generate/storyboard/")),
      page.getByRole("button", { name: /^生成分镜(?:\s|$)/ }).click(),
    ]);
    expect(queued.ok(), await queued.text()).toBe(true);
    await expect.poll(() => calls.length, { timeout: 15_000 }).toBe(1);
    const { images, prompt } = calls[0];
    await checkInputs(page, images, [...shot.sheets, png]);
    expect(prompt).toContain(`图${names.length + 1}为构图参考图`);
    expect(prompt).toContain("蓝色人偶对应图1");
    expect(prompt).toContain("橙色人偶对应图2");
    await checkFrame(page, png, lens, ratio === "9:16");
    const formal = page.getByRole("img", { name: "分镜 1 分镜图", exact: true });
    await expect(formal).toBeVisible({ timeout: 15_000 });
    await page.reload();
    await expect(formal).toBeVisible();
    const response = await page.request.get((await formal.getAttribute("src"))!);
    await expect(response).toBeOK();
    expect(hash(await response.body())).not.toBe(hash(png));
    await shot.read("generated");
    await screenshot(page, "generated");
    expect(calls).toHaveLength(1);
  });
}

async function save(dialog: Locator) {
  const [response] = await Promise.all([
    dialog.page().waitForResponse("**/director/draft"),
    button(dialog, "保存草稿").click(),
  ]);
  expect(response.ok(), await response.text()).toBe(true);
  await expect(button(dialog, "截取构图")).toBeEnabled();
}

test("draft: drag, undo, switch cameras, restore and unbind without generating", async ({ page, instance, calls }) => {
  const shot = await createShot(page, instance, pair);
  const dialog = await open(page);
  await button(dialog, "正面").click();
  const canvas = dialog.locator("canvas");
  await canvas.scrollIntoViewIfNeeded();
  const rect = await canvas.boundingBox();
  if (!rect) throw new Error("Director viewport missing");
  // Front view: pick the positive X handle just to the right of the first
  // actor's feet. Both the projection and gizmo scale with viewport height.
  const before = await position(dialog).inputValue();
  const x = rect.x + rect.width / 2 - rect.height * 0.1;
  const y = rect.y + rect.height * 0.694;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 65, y, { steps: 10 });
  await page.mouse.up();
  await expect(position(dialog)).not.toHaveValue(before);
  await screenshot(page, "dragged");
  await button(dialog, "撤销").click();
  await expect(position(dialog)).toHaveValue(before);
  await editX(dialog, "-1.2");
  await button(dialog, "坐下").click();
  await camera(dialog).selectOption("shoulder-b");
  await save(dialog);
  await close(dialog);
  await page.reload();
  await open(page);
  await expect(position(dialog)).toHaveValue("-1.2");
  await expect(button(dialog, "坐下")).toHaveAttribute("aria-pressed", "true");
  await expect(camera(dialog)).toHaveValue("shoulder-b");
  const saved = await shot.read("saved");
  expect(saved.applied).toBeNull();
  expect(saved.scene.objects[0]).toMatchObject({ position: [-1.2, 0, 0], pose: "sit" });
  const png = await capture(dialog, pair.length);
  await camera(dialog).selectOption("wide");
  await expect(button(dialog, "应用到分镜")).toHaveCount(0);
  await button(dialog, "恢复拍摄时的片场").click();
  await expect(camera(dialog)).toHaveValue("shoulder-b");
  const gate = Promise.withResolvers<void>();
  await page.route("**/director/apply", async (route) => {
    await gate.promise;
    await route.continue();
  });
  try {
    await Promise.all([page.waitForRequest("**/director/apply"), button(dialog, "应用到分镜").click()]);
    await expect(button(dialog, "截取构图")).toBeDisabled();
    expect((await shot.read("upload-pending")).applied).toBeNull();
  } finally {
    gate.resolve();
  }
  await expect(button(dialog, "恢复为草稿")).toBeEnabled();
  await editX(dialog, "-0.5");
  await save(dialog);
  const changed = await shot.read("changed");
  expect(changed.applied?.image_digest).toBe(hash(png));
  expect(changed.scene_digest).not.toBe(changed.applied?.scene_digest);
  await screenshot(page, "changed");
  await Promise.all([page.waitForResponse("**/director/draft"), button(dialog, "恢复为草稿").click()]);
  await expect(position(dialog)).toHaveValue("-1.2");
  await close(dialog);
  await page.reload();
  const restored = await shot.read("restored");
  expect(restored.scene).toEqual(saved.scene);
  expect(restored.applied).toEqual(changed.applied);
  await expect(page.getByRole("img", { name: "已应用构图" })).toBeVisible();
  await screenshot(page, "restored");
  await page.addInitScript(() => Object.defineProperty(window, "WebGL2RenderingContext", { value: undefined }));
  await page.reload();
  await trigger(page).click();
  await expect(dialog.getByText(/WebGL 2 不可用/)).toBeVisible();
  await expect(dialog.getByRole("img", { name: "已应用构图" })).toBeVisible();
  await screenshot(page, "no-webgl");
  await button(dialog, "移除构图").click();
  await expect(button(dialog, "移除构图")).toHaveCount(0);
  await close(dialog);
  await page.reload();
  await expect(page.getByRole("textbox", { name: "分镜图提示词" })).toBeEditable();
  await expect(page.getByRole("img", { name: "已应用构图" })).toHaveCount(0);
  const removed = await shot.read("removed");
  expect(removed.applied).toBeNull();
  expect(removed.scene).toEqual(saved.scene);
  await screenshot(page, "removed");
  expect(calls).toHaveLength(0);
});

test("conflict: failed saves and a stale second tab preserve the local edits", async ({ page, instance, calls }) => {
  const shot = await createShot(page, instance, pair);
  const first = await open(page);
  const other = await page.context().newPage();
  await other.goto(page.url());
  const second = await open(other);
  await editX(first, "-1.4");
  await page.route("**/director/draft", (route) => route.abort("failed"), { times: 1 });
  await button(first, "保存草稿").click();
  await expect(first.getByRole("alert")).toBeVisible();
  await expect(position(first)).toHaveValue("-1.4");
  await save(first);
  await editX(second, "-1.6");
  const [failed] = await Promise.all([other.waitForResponse("**/director/draft"), button(second, "保存草稿").click()]);
  expect(failed.status()).toBe(409);
  await expect(second.getByRole("alert")).toContainText("片场或剧本已变更");
  await expect(position(second)).toHaveValue("-1.6");
  const [download] = await Promise.all([other.waitForEvent("download"), button(second, "导出本地草稿").click()]);
  expect(JSON.parse(readFileSync(await download.path(), "utf8"))).toMatchObject({
    objects: [expect.objectContaining({ position: [-1.6, 0, 0] }), expect.anything()],
  });
  await screenshot(other, "conflict");
  await other.close();
  await close(first);
  await page.reload();
  await open(page);
  await expect(position(first)).toHaveValue("-1.4");
  expect((await shot.read("winner")).revision).toBe(1);
  await close(first);
  await expect(page.getByRole("textbox", { name: "分镜图提示词" })).toBeEditable();
  expect(calls).toHaveLength(0);
});

test("lost-context: disables capture but leaves the timeline usable", async ({ page, instance, calls }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.addInitScript(() => localStorage.setItem("arcreel_theme", "dark"));
  const longName = "AlexandraAleksandrovna".repeat(2);
  await createShot(page, instance, [longName]);
  const dialog = await open(page);
  await expect(button(dialog, `选择 ${longName}`)).toBeVisible();
  await expect(button(dialog, "截取构图")).toBeInViewport();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await screenshot(page, "narrow-dark");
  await dialog.locator("canvas").evaluate((canvas: HTMLCanvasElement) => {
    const extension = canvas.getContext("webgl2")?.getExtension("WEBGL_lose_context");
    if (!extension) throw new Error("WEBGL_lose_context is unavailable");
    extension.loseContext();
  });
  await expect(button(dialog, "截取构图")).toBeDisabled();
  await expect(dialog.getByText(/WebGL 2 不可用/)).toBeVisible();
  await screenshot(page, "lost-context");
  await close(dialog);
  await expect(page.getByRole("textbox", { name: "分镜图提示词" })).toBeEditable();
  expect(calls).toHaveLength(0);
});

test("limit: the fifteenth image is reported, not dropped or submitted", async ({ page, instance, calls }) => {
  const names = Array.from({ length: 14 }, (_, i) => `演员${i + 1}`);
  const shot = await createShot(page, instance, names);
  const dialog = await open(page);
  await capture(dialog, names.length);
  const card = dialog.getByRole("article");
  await expect(card).toContainText("参考图 15 张 / 14");
  await expect(card).toContainText("超出当前模型的参考图数量限制");
  await button(card, "应用到分镜").scrollIntoViewIfNeeded();
  await screenshot(page, "limit-preview");
  await button(card, "应用到分镜").click();
  await expect(dialog.getByRole("img", { name: "已应用构图" })).toBeVisible();
  await close(dialog);
  await page.reload();
  expect((await shot.read("limit")).applied?.mapping).toHaveLength(names.length);
  const [rejected] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === "POST" && r.url().includes("/generate/storyboard/")),
    page.getByRole("button", { name: /^生成分镜(?:\s|$)/ }).click(),
  ]);
  expect(rejected.status()).toBeGreaterThanOrEqual(400);
  expect(rejected.status()).toBeLessThan(500);
  expect(await rejected.text()).toContain("构图参考图");
  await expect(page.getByRole("textbox", { name: "分镜图提示词" })).toBeEditable();
  await screenshot(page, "limit-rejected");
  expect(calls).toHaveLength(0);
});
