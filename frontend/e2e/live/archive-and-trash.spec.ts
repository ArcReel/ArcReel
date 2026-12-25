import { createReadStream, readFileSync, statSync } from "node:fs";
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

async function seedProjectWithCharacter(
  request: APIRequestContext,
  projectName: string,
  title: string,
  characterName: string,
  description: string,
): Promise<void> {
  await post(request, `${API}/projects`, {
    name: projectName,
    title,
    generation_mode: "storyboard",
  });
  await post(request, `${API}/projects/${projectName}/characters`, {
    name: characterName,
    description,
  });
  const upload = await request.post(
    `${API}/projects/${projectName}/upload/character?name=${encodeURIComponent(characterName)}`,
    {
      multipart: { file: createReadStream(PNG) },
    },
  );
  await expect(upload).toBeOK();
}

test("project archive exports a valid ZIP and re-imports with duplicate-ID rename and reload readback", async ({
  page,
  request,
}) => {
  await post(request, `${API}/onboarding/seen`, {});

  const sourcePngBytes = readFileSync(PNG);
  const projectName = "live-archive-src";
  const projectTitle = "归档导出源项目";
  const characterName = "林夕";
  const characterDesc = "穿深蓝大衣的旧书修复师，右腕戴铜表。";
  await seedProjectWithCharacter(request, projectName, projectTitle, characterName, characterDesc);

  await post(request, `${API}/projects/${projectName}/episodes`, {
    title: "第一集·雨夜书店",
    source_text: "雨滴打在玻璃窗上，林夕点亮了台灯。",
  });

  // 1. Export the project archive from the lobby card menu and capture the downloaded ZIP.
  await page.goto("/app/studio");
  await page.getByRole("button", { name: `「${projectTitle}」的更多操作` }).click();
  await page.getByRole("menuitem", { name: "导出" }).click();

  const exportDialog = page.getByRole("dialog", { name: "选择导出范围" });
  await expect(exportDialog).toBeVisible();
  await exportDialog.getByText(/^(?:全部数据)$/, { exact: true }).click();

  const downloadPromise = page.waitForEvent("download");
  await exportDialog.getByRole("button", { name: "导出", exact: true }).click();
  const download = await downloadPromise;
  const archivePath = await download.path();
  expect(archivePath).toBeTruthy();
  expect(statSync(archivePath).size).toBeGreaterThan(100);

  // Dismiss export diagnostics dialog (this seeded episode intentionally has no generated script yet).
  const diagnosticsDialog = page.getByRole("dialog", { name: "导出诊断" });
  await expect(diagnosticsDialog).toBeVisible();
  await diagnosticsDialog.getByRole("button", { name: "关闭" }).click();
  await expect(diagnosticsDialog).toBeHidden();

  // 2. Re-import the downloaded ZIP via the lobby import button, resolving the duplicate project ID conflict.
  const fileChooserPromise = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "新建项目" }).click();
  await page.getByText(/^(?:从备份导入)$/, { exact: true }).click();
  await page.getByRole("button", { name: "选择备份文件" }).click();
  const chooser = await fileChooserPromise;
  await chooser.setFiles(archivePath);

  const conflictDialog = page.getByRole("alertdialog", { name: "项目 ID 已存在" });
  await expect(conflictDialog).toBeVisible();
  await expect(conflictDialog).toContainText(`项目 ID「${projectName}」`);

  const importSuccessReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "POST" &&
      new URL(resp.url()).pathname === `${API}/projects/import` &&
      resp.status() === 200,
  );
  await conflictDialog.getByRole("button", { name: "自动重命名导入" }).click();
  const importPayload = (await (await importSuccessReply).json()) as {
    project_name: string;
    diagnostics: { auto_fixed: unknown[]; warnings: unknown[] };
  };
  const importedName = importPayload.project_name;
  expect(importedName).toBeTruthy();
  expect(importedName).not.toBe(projectName);

  // Branch deterministically on returned diagnostics: when findings exist the UI
  // opens the diagnostics dialog and navigates only after the user closes it.
  const hasImportFindings =
    importPayload.diagnostics.auto_fixed.length > 0 || importPayload.diagnostics.warnings.length > 0;
  const importDiagnostics = page.getByRole("dialog", { name: "导入诊断" });
  if (hasImportFindings) {
    await expect(importDiagnostics).toBeVisible();
    await importDiagnostics.getByRole("button", { name: "关闭" }).click();
    await expect(importDiagnostics).toBeHidden();
  }
  await page.waitForURL(new RegExp(`/app/studio/${importedName}`));

  // 3. Reload readback confirms character metadata, sheet bytes, and episode survived export → import.
  await page.goto(`/app/studio/${importedName}/assets`);
  await expect(page.getByRole("button", { name: characterName, exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: characterName, exact: true })).toBeVisible();

  const importedResp = await request.get(`${API}/projects/${importedName}`);
  await expect(importedResp).toBeOK();
  const importedBody = (await importedResp.json()) as {
    project: {
      title: string;
      characters: Record<string, { description: string; character_sheet: string }>;
      episodes: Array<{ episode: number; title: string }>;
    };
  };
  expect(importedBody).toMatchObject({
    project: {
      title: projectTitle,
      characters: {
        [characterName]: {
          description: characterDesc,
          character_sheet: expect.stringMatching(/^characters\//),
        },
      },
      episodes: [expect.objectContaining({ episode: 1, title: "第一集·雨夜书店" })],
    },
  });
  const importedSheetPath = importedBody.project.characters[characterName].character_sheet;
  const importedSheetResp = await request.get(
    `${API}/files/${encodeURIComponent(importedName)}/${importedSheetPath.split("/").map(encodeURIComponent).join("/")}`,
  );
  await expect(importedSheetResp).toBeOK();
  expect(Buffer.from(await importedSheetResp.body()).equals(sourcePngBytes)).toBe(true);
});

test("project-internal trash and whole-project trash support delete, SSE sync, reload readback, and atomic restore", async ({
  page,
  request,
}) => {
  await post(request, `${API}/onboarding/seen`, {});

  const sourcePngBytes = readFileSync(PNG);
  const projectName = "live-trash-flow";
  const projectTitle = "回收站闭环项目";
  const sentinelProjectName = "live-trash-sentinel";
  const sentinelProjectTitle = "回收站参照项目";
  const characterName = "陈默";
  const characterDesc = "擅长修表的钟表匠，随身携带放大镜。";
  const sseCharacterName = "沈听澜";
  await post(request, `${API}/projects`, {
    name: sentinelProjectName,
    title: sentinelProjectTitle,
    generation_mode: "storyboard",
  });
  await seedProjectWithCharacter(request, projectName, projectTitle, characterName, characterDesc);
  await post(request, `${API}/projects/${projectName}/characters`, {
    name: sseCharacterName,
    description: "通过独立客户端删除以验证 SSE 实时同步的角色。",
  });

  // 1. Open characters page with real SSE connected; wait until the browser actually receives
  // the initial `event: snapshot` frame (guaranteeing server queue registration & baseline read),
  // then verify an out-of-band delete from an independent API client updates the open page purely via SSE.
  await page.addInitScript(
    ({ streamPath }) => {
      const win = window as unknown as { __e2eSseSnapshotReceived?: boolean };
      win.__e2eSseSnapshotReceived = false;
      const origFetch = window.fetch.bind(window);
      window.fetch = async (...args: Parameters<typeof fetch>) => {
        const res = await origFetch(...args);
        const input = args[0];
        const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        if (res.ok && new URL(rawUrl, window.location.origin).pathname === streamPath && res.body) {
          const reader = res.clone().body?.getReader();
          if (reader) {
            const decoder = new TextDecoder();
            void (async () => {
              let buffer = "";
              try {
                while (true) {
                  const { done, value } = await reader.read();
                  if (done) break;
                  buffer += decoder.decode(value, { stream: true });
                  if (buffer.includes("event: snapshot") || buffer.includes("event:snapshot")) {
                    win.__e2eSseSnapshotReceived = true;
                    await reader.cancel();
                    break;
                  }
                }
              } catch {
                // Stream closed on navigation or teardown.
              }
            })();
          }
        }
        return res;
      };
    },
    { streamPath: `${API}/projects/${projectName}/events/stream` },
  );
  const eventStreamReady = page.waitForResponse(
    (resp) => new URL(resp.url()).pathname === `${API}/projects/${projectName}/events/stream` && resp.status() === 200,
  );
  await page.goto(`/app/studio/${projectName}/assets`);
  await eventStreamReady;
  await page.waitForFunction(() => Boolean((window as unknown as { __e2eSseSnapshotReceived?: boolean }).__e2eSseSnapshotReceived));
  await expect(page.getByRole("button", { name: characterName, exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: sseCharacterName, exact: true })).toBeVisible();

  const outOfBandDelete = await request.delete(
    `${API}/projects/${projectName}/characters/${encodeURIComponent(sseCharacterName)}`,
  );
  await expect(outOfBandDelete).toBeOK();
  await expect(page.getByRole("button", { name: sseCharacterName, exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: characterName, exact: true }).click();
  await page.getByRole("button", { name: `「${characterName}」的更多操作` }).click();
  await page.getByRole("menuitem", { name: "删除" }).click();
  const deleteAssetDialog = page.getByRole("alertdialog");
  await expect(deleteAssetDialog).toBeVisible();
  const deleteAssetReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "DELETE" &&
      new URL(resp.url()).pathname === `${API}/projects/${projectName}/characters/${encodeURIComponent(characterName)}`,
  );
  await deleteAssetDialog.getByRole("button", { name: "删除", exact: true }).click();
  expect((await deleteAssetReply).ok()).toBe(true);
  await expect(page.getByRole("button", { name: characterName, exact: true })).toHaveCount(0);

  // 2. Open project trash tab, reload to verify persistence, restore the character, and verify reload readback.
  const fileSections = page.getByRole("tablist", { name: "文件视图分区" });
  const initialFileView = page.waitForResponse(
    (resp) =>
      resp.request().method() === "GET" &&
      new URL(resp.url()).pathname === `${API}/projects/${projectName}/file-view` &&
      resp.status() === 200,
  );
  await page.goto(`/app/studio/${projectName}/settings?tab=files`);
  await initialFileView;
  await expect(fileSections).toBeVisible();
  const reloadedFileView = page.waitForResponse(
    (resp) =>
      resp.request().method() === "GET" &&
      new URL(resp.url()).pathname === `${API}/projects/${projectName}/file-view` &&
      resp.status() === 200,
  );
  await page.reload();
  await reloadedFileView;
  await expect(fileSections).toBeVisible();
  const trashTab = fileSections.getByRole("tab", { name: "项目回收站" });
  const trashListingReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "GET" &&
      new URL(resp.url()).pathname === `${API}/projects/${projectName}/trash` &&
      resp.status() === 200,
  );
  await trashTab.click();
  await expect(trashTab).toHaveAttribute("aria-selected", "true");
  await trashListingReply;
  await expect(page.getByText(characterName)).toBeVisible();

  const restoreAssetReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "POST" &&
      new URL(resp.url()).pathname.startsWith(`${API}/projects/${projectName}/trash/`) &&
      new URL(resp.url()).pathname.endsWith("/restore"),
  );
  await page.getByRole("button", { name: "恢复", exact: true }).first().click();
  expect((await restoreAssetReply).ok()).toBe(true);

  await page.goto(`/app/studio/${projectName}/assets`);
  await page.reload();
  await expect(page.getByRole("button", { name: characterName, exact: true })).toBeVisible();

  // The last object survives a fresh tab, including project-level routes without an episode.
  const lobby = await page.context().newPage();
  await lobby.goto("/app/studio");
  await expect(lobby.getByRole("link", { name: new RegExp(projectTitle) })).toHaveAttribute(
    "href", `/app/studio/${projectName}/assets`,
  );
  await lobby.close();

  // 3. Soft-delete the whole project from the lobby, reload to verify removal, then restore from General settings.
  await page.goto("/app/studio");
  await page.getByRole("button", { name: `「${projectTitle}」的更多操作` }).click();
  await page.getByRole("menuitem", { name: "删除" }).click();
  const deleteProjectDialog = page.getByRole("alertdialog", { name: `删除「${projectTitle}」？` });
  const deleteProjectReply = page.waitForResponse(
    (resp) => resp.request().method() === "DELETE" && new URL(resp.url()).pathname === `${API}/projects/${projectName}`,
  );
  await deleteProjectDialog.getByRole("button", { name: "删除项目" }).click();
  expect((await deleteProjectReply).ok()).toBe(true);

  await page.reload();
  // Wait for a surviving sibling project's card to render so the post-reload project list has definitively loaded.
  await expect(page.getByRole("link", { name: new RegExp(sentinelProjectTitle) })).toBeVisible();
  await expect(page.getByRole("link", { name: new RegExp(projectTitle) })).toHaveCount(0);

  await page.getByRole("link", { name: "全局设置" }).click();
  await page.getByRole("link", { name: "存储与回收站" }).click();
  await page.getByRole("link", { name: "回收站", exact: true }).click();
  const restoreProjectReply = page.waitForResponse(
    (resp) =>
      resp.request().method() === "POST" &&
      new URL(resp.url()).pathname.startsWith(`${API}/deleted-projects/`) &&
      new URL(resp.url()).pathname.endsWith("/restore"),
  );
  await page.getByRole("button", { name: `恢复「${projectTitle}」` }).click();
  expect((await restoreProjectReply).ok()).toBe(true);
  await page.getByRole("button", { name: /回到大厅/ }).click();

  // 4. Reload lobby & project characters to prove full metadata + sheet durability across soft-delete/restore.
  await page.reload();
  await expect(page.getByRole("link", { name: new RegExp(projectTitle) })).toBeVisible();
  await page.goto(`/app/studio/${projectName}/assets`);
  await page.reload();
  await expect(page.getByRole("button", { name: characterName, exact: true })).toBeVisible();

  const restoredProject = await request.get(`${API}/projects/${projectName}`);
  await expect(restoredProject).toBeOK();
  const restoredBody = (await restoredProject.json()) as {
    project: {
      title: string;
      characters: Record<string, { description: string; character_sheet: string }>;
    };
  };
  expect(restoredBody).toMatchObject({
    project: {
      title: projectTitle,
      characters: {
        [characterName]: {
          description: characterDesc,
          character_sheet: expect.stringMatching(/^characters\//),
        },
      },
    },
  });
  const restoredSheetPath = restoredBody.project.characters[characterName].character_sheet;
  const restoredSheetResp = await request.get(
    `${API}/files/${encodeURIComponent(projectName)}/${restoredSheetPath.split("/").map(encodeURIComponent).join("/")}`,
  );
  await expect(restoredSheetResp).toBeOK();
  expect(Buffer.from(await restoredSheetResp.body()).equals(sourcePngBytes)).toBe(true);
});
