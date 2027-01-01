import { expect, type Page, type ElectronApplication } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync } from "node:fs";
import { basename, join, resolve } from "node:path";

export const python = resolve(
  "..",
  ".venv",
  process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);
export async function seed(
  page: Page,
  data: string,
  origin: string,
  token?: string,
) {
  const headers: Record<string, string> = token
    ? { Authorization: "Bearer " + token }
    : {};
  const project = "/api/v1/projects/phase3";
  async function post(path: string, body?: object) {
    const response = await page.request.post(origin + path, {
      data: body,
      headers,
    });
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
    await page.request.get(origin + project + "/scripts/episode_1.json", {
      headers,
    })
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

export async function exportDraft(
  page: Page,
  app: ElectronApplication,
  drafts: string,
) {
  const button = page.locator('[data-studio-mount="export"] button');
  await button.click();
  await page.getByText("剪映草稿", { exact: true }).click();
  await app.evaluate(({ dialog }, dir) => {
    Object.assign(dialog, {
      showOpenDialog: async () => ({ canceled: false, filePaths: [dir] }),
    });
  }, drafts);
  await page.getByText("选择目录", { exact: true }).click();
  await expect(page.getByLabel("草稿目录路径")).toHaveValue(drafts);
  await page.getByRole("button", { name: "导出剪映草稿", exact: true }).click();
  await page
    .getByRole("button", { name: "写入剪映草稿目录" })
    .click({ timeout: 30000 });
  await expect(page.getByText(/在访达中显示|在资源管理器中显示/)).toBeVisible();
  const installed = readdirSync(drafts);
  expect(installed).toHaveLength(1);
  const folder = join(drafts, installed[0]);
  const draft = JSON.parse(
    readFileSync(join(folder, "draft_info.json"), "utf8"),
  );
  expect(draft.materials.videos).toHaveLength(1);
  const [video] = draft.materials.videos;
  expect(video.type).toBe("video");
  expect(video.id).toBeTruthy();
  const filename = basename(video.path);
  expect(filename).toMatch(/^E1S01_v1_.+\.mp4$/);
  const asset = join(folder, "assets", filename);
  expect(resolve(video.path)).toBe(asset);
  expect(readFileSync(asset).length).toBeGreaterThan(0);
  expect(draft.tracks).toContainEqual(
    expect.objectContaining({
      type: "video",
      segments: expect.arrayContaining([
        expect.objectContaining({ material_id: video.id }),
      ]),
    }),
  );
}
