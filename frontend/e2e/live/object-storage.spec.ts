import { expect, test } from "./live-fixture.ts";
import { post } from "./request.ts";

const API = "/api/v1";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

test("object storage config persists across reload, passes 5-step S3 probe, switches target, and deletes cleanly", async ({
  page,
  request,
  baseURL,
}) => {
  await post(request, `${API}/onboarding/seen`, {});

  async function openStorage(reload = false) {
    if (reload) await page.reload();
    else await page.goto("/app/settings?section=media-storage");
    await page.waitForFunction(() => !!document.querySelector('[role="radiogroup"]'), undefined, { timeout: 5000 });
  }
  await openStorage();

  const targets = page.getByRole("radiogroup", { name: "新增图片保存位置" });
  await expect(targets.getByRole("radio", { name: /^本地/ })).toBeChecked();
  await expect(targets.getByRole("radio", { name: /^对象存储/ })).toHaveAttribute("aria-disabled", "true");

  // 1. Configure S3-compatible connection targeting the loopback transport stub.
  const bucketName = "live-e2e-bucket";
  const secretKey = "SECRET_LIVE_E2E_KEY_9999";
  await page.getByRole("button", { name: "配置对象存储" }).click();
  const dialog = page.getByRole("dialog", { name: "配置对象存储" });
  await expect(dialog).toBeVisible();

  // Selecting MinIO preset sets path addressing style and us-east-1 region.
  await dialog.getByRole("button", { name: "MinIO" }).click();
  await expect(dialog.getByLabel("区域")).toHaveValue("us-east-1");
  await expect(dialog.getByRole("combobox", { name: "寻址风格" })).toContainText("路径风格");

  await dialog.getByLabel("Endpoint").fill(`${baseURL}/__playwright/s3`);
  await dialog.getByLabel("桶名").fill(bucketName);
  await dialog.getByLabel("Access Key ID").fill("AKIA_LIVE_E2E_0001");
  await dialog.getByLabel("Secret Access Key").fill(secretKey);

  try {
    const saveReply = page.waitForResponse(
      (resp) => resp.request().method() === "PUT" && new URL(resp.url()).pathname === `${API}/object-storage/connection`,
    );
    await dialog.getByRole("button", { name: "保存" }).click();
    expect((await saveReply).ok()).toBe(true);
    await expect(dialog).toBeHidden();

    await openStorage(true);
    const connection = await request.get(`${API}/object-storage/connection`);
    await expect(connection).toBeOK();
    const settings: unknown = await connection.json();
    expect(settings).toMatchObject({ connection: { bucket: bucketName } });
    expect(JSON.stringify(settings)).not.toContain(secretKey);
    await expect(page.getByText(bucketName)).toBeVisible();
    await expect(page.getByText(secretKey)).toHaveCount(0);
    await expect(targets.getByRole("radio", { name: /^本地/ })).toBeChecked();
    await expect(targets.getByRole("radio", { name: /^对象存储/ })).not.toHaveAttribute("aria-disabled", "true");

    await page.getByRole("button", { name: "编辑对象存储" }).click();
    const editor = page.getByRole("dialog", { name: "编辑对象存储" });
    await expect(editor.getByLabel("Secret Access Key")).toHaveValue("");
    await page.keyboard.press("Escape");
    await expect(editor).toBeHidden();

    // 3. Run the real 5-step boto3 + presigned GET probe against /__playwright/s3.
    const probeReply = page.waitForResponse(
      (resp) =>
        resp.request().method() === "POST" && new URL(resp.url()).pathname === `${API}/object-storage/connection/test`,
    );
    await page.getByRole("button", { name: "测试连接" }).click();
    const probeResp = await probeReply;
    expect(probeResp.ok()).toBe(true);
    expect(await probeResp.json()).toMatchObject({
      success: true,
      steps: [
        { step: "head_bucket", status: "passed" },
        { step: "put_object", status: "passed" },
        { step: "head_object", status: "passed" },
        { step: "presigned_get", status: "passed" },
        { step: "delete_object", status: "passed" },
      ],
    });
    await expect(page.getByText("ArcReel 实例侧存储测试通过")).toBeVisible();

    // 4. Switch new-image target to object storage and verify persistence across full page reload.
    const waitForTarget = () => page.waitForResponse(
      (resp) =>
        resp.request().method() === "PUT" &&
        new URL(resp.url()).pathname === `${API}/object-storage/new-image-target`,
    );
    const targetReply = waitForTarget();
    await targets.getByRole("radio", { name: /^对象存储/ }).click();
    expect((await targetReply).ok()).toBe(true);
    await expect(targets.getByRole("radio", { name: /^对象存储/ })).toBeChecked();

    await openStorage(true);
    await expect(targets.getByRole("radio", { name: /^对象存储/ })).toBeChecked();

    // 5. Switch back to local, delete the object storage connection, and verify reload shows clean unconfigured state.
    const resetTargetReply = waitForTarget();
    await targets.getByRole("radio", { name: /^本地/ }).click();
    expect((await resetTargetReply).ok()).toBe(true);

    await page.getByRole("button", { name: "删除对象存储连接" }).click();
    const deleteDialog = page.getByRole("alertdialog");
    await expect(deleteDialog).toBeVisible();
    const deleteReply = page.waitForResponse(
      (resp) =>
        resp.request().method() === "DELETE" && new URL(resp.url()).pathname === `${API}/object-storage/connection`,
    );
    await deleteDialog.getByRole("button", { name: "删除", exact: true }).click();
    expect((await deleteReply).ok()).toBe(true);

    await openStorage(true);
    await expect(page.getByText(bucketName)).toHaveCount(0);
    await expect(targets.getByRole("radio", { name: /^对象存储/ })).toHaveAttribute("aria-disabled", "true");
  } finally {
    // Guarantee shared live backend returns to local storage target with no lingering connection on mid-test failure.
    const resetResp = await request.put(`${API}/object-storage/new-image-target`, { data: { target: "local" } });
    expect(resetResp.ok(), await resetResp.text()).toBe(true);
    const delResp = await request.delete(`${API}/object-storage/connection?reset_new_image_target=true`);
    expect([200, 204, 404], await delResp.text()).toContain(delResp.status());
  }
});
