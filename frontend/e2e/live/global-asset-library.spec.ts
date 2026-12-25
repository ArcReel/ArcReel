import { createReadStream, readFileSync } from "node:fs";
import type { APIRequestContext } from "@playwright/test";
import { expect, test } from "./live-fixture.ts";

const API = "/api/v1";
const PNG = new URL("../../public/android-chrome-192x192.png", import.meta.url);

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

async function post<T>(request: APIRequestContext, path: string, data?: unknown): Promise<T> {
  const response = await request.post(path, { data });
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as T;
}

test("global asset library CRUD persists across reload, applies to a project, and deletes cleanly", async ({
  page,
  request,
}) => {
  await post(request, `${API}/onboarding/seen`, {});
  const targetProject = "live-asset-lib-target";
  const targetTitle = "全局资产库应用目标";
  await post(request, `${API}/projects`, {
    name: targetProject,
    title: targetTitle,
    generation_mode: "storyboard",
  });

  // 1. Create a global character asset with a real PNG sheet.
  const assetName = "沈砚";
  const createdResp = await request.post(`${API}/assets`, {
    multipart: {
      type: "character",
      name: assetName,
      description: "初始角色设定：旧书店掌柜。",
      voice_style: "低沉温和",
      image: createReadStream(PNG),
    },
  });
  await expect(createdResp).toBeOK();
  const { asset } = (await createdResp.json()) as { asset: { id: string } };

  // 2. Open /app/assets, edit description in the inspector, save, and verify reload readback.
  await page.goto("/app/assets");
  await page.getByRole("button", { name: "资产", exact: true }).click();
  await page.getByRole("button", { name: assetName, exact: true }).click();
  const sheet = page.getByRole("complementary", { name: assetName });
  await expect(sheet).toBeVisible();

  const updatedDescription = "更新后的角色设定：旧书店掌柜，戴圆框眼镜，随身带着青铜书签。";
  await sheet.getByLabel("描述").fill(updatedDescription);
  const saveReply = page.waitForResponse(
    (resp) => resp.request().method() === "PATCH" && new URL(resp.url()).pathname === `${API}/assets/${asset.id}`,
  );
  await sheet.getByRole("button", { name: "保存" }).click();
  expect((await saveReply).ok()).toBe(true);

  await page.reload();
  await page.getByRole("button", { name: assetName, exact: true }).click();
  await expect(sheet.getByLabel("描述")).toHaveValue(updatedDescription);
  await page.keyboard.press("Escape");
  await expect(sheet).toBeHidden();

  // 3. Apply the updated global asset to the real target project via UI dialog.
  await page.getByRole("button", { name: `「${assetName}」的更多操作` }).click();
  await page.getByRole("menuitem", { name: "应用到项目…" }).click();
  const applyDialog = page.getByRole("dialog", { name: `把「${assetName}」应用到项目` });
  await applyDialog.getByRole("combobox", { name: "目标项目" }).click();
  await page.getByRole("option", { name: targetTitle }).click();
  const applyReply = page.waitForResponse(
    (resp) => resp.request().method() === "POST" && new URL(resp.url()).pathname === `${API}/assets/apply-to-project`,
  );
  await applyDialog.getByRole("button", { name: "应用", exact: true }).click();
  expect((await applyReply).ok()).toBe(true);
  await expect(applyDialog).toBeHidden();

  // Verify applied character and sheet persisted in the target project across reload.
  await page.goto(`/app/studio/${targetProject}/assets`);
  await expect(page.getByRole("button", { name: assetName, exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: assetName, exact: true })).toBeVisible();

  const projectResp = await request.get(`${API}/projects/${targetProject}`);
  await expect(projectResp).toBeOK();
  expect(await projectResp.json()).toMatchObject({
    project: {
      characters: {
        [assetName]: {
          description: updatedDescription,
          character_sheet: expect.stringMatching(/^characters\//),
        },
      },
    },
  });

  // 4. Delete the global asset from /app/assets and confirm reload removes it while project copy stays intact.
  await page.goto("/app/assets");
  await page.getByRole("button", { name: "资产", exact: true }).click();
  await page.getByRole("button", { name: `「${assetName}」的更多操作` }).click();
  await page.getByRole("menuitem", { name: "删除" }).click();
  const deleteDialog = page.getByRole("alertdialog", { name: `删除角色「${assetName}」？` });
  const deleteReply = page.waitForResponse(
    (resp) => resp.request().method() === "DELETE" && new URL(resp.url()).pathname === `${API}/assets/${asset.id}`,
  );
  await deleteDialog.getByRole("button", { name: "删除", exact: true }).click();
  expect((await deleteReply).ok()).toBe(true);

  await page.reload();
  await expect(page.getByRole("button", { name: assetName, exact: true })).toHaveCount(0);

  const projectAfterDelete = await request.get(`${API}/projects/${targetProject}`);
  await expect(projectAfterDelete).toBeOK();
  const projectAfterDeleteBody = (await projectAfterDelete.json()) as {
    project: { characters: Record<string, { description: string; character_sheet: string }> };
  };
  expect(projectAfterDeleteBody).toMatchObject({
    project: {
      characters: {
        [assetName]: {
          description: updatedDescription,
          character_sheet: expect.stringMatching(/^characters\//),
        },
      },
    },
  });
  const sheetPath = projectAfterDeleteBody.project.characters[assetName].character_sheet;
  const sheetResp = await request.get(
    `${API}/files/${encodeURIComponent(targetProject)}/${sheetPath.split("/").map(encodeURIComponent).join("/")}`,
  );
  await expect(sheetResp).toBeOK();
  expect(Buffer.from(await sheetResp.body()).equals(readFileSync(PNG))).toBe(true);
});

test("global material upload uses a thumbnail and keeps the generation draft through preview", async ({
  page,
  request,
}) => {
  await post(request, `${API}/onboarding/seen`, {});
  await page.goto("/app/assets");
  const picker = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "上传", exact: true }).click();
  await (await picker).setFiles({ name: "sunrise.png", mimeType: "image/png", buffer: readFileSync(PNG) });
  const gallery = page.getByRole("region", { name: "素材" });
  const card = gallery.getByRole("button", { name: /^sunrise/ });
  await expect(card.locator("img")).toHaveAttribute("src", /global-materials\/images\/.*\?w=640/);
  await expect
    .poll(() => card.locator("img").evaluate((image: HTMLImageElement) => image.naturalWidth))
    .toBeGreaterThan(0);
  await gallery.getByRole("article").filter({ hasText: "sunrise" }).getByRole("button", { name: "用作参考" }).click();
  const prompt = page.getByRole("textbox", { name: "描述想生成的画面" });
  await prompt.fill("云海日出");
  await card.click();
  const preview = page.getByRole("dialog", { name: "sunrise" });
  await expect(preview).toBeVisible();
  await expect(preview.locator("img")).toHaveCount(1);
  await expect(preview.locator("img")).not.toHaveAttribute("src", /\?w=/);
  await page.keyboard.press("Escape");
  await expect(prompt).toHaveValue("云海日出");
  await expect(page.getByRole("button", { name: /参考图 · sunrise/ })).toBeVisible();
});
