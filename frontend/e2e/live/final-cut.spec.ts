import { execFile } from "node:child_process";
import { readFile } from "node:fs/promises";
import { promisify } from "node:util";
import { expect, test } from "./live-fixture.ts";
import { post } from "./request.ts";

const run = promisify(execFile);
const repoRoot = new URL("../../../", import.meta.url);

test("按脚本建时间线，保存定格后下载可播放的成片", async ({ page, request }, testInfo) => {
  const name = `live-final-cut-${testInfo.repeatEachIndex}-${testInfo.retry}`;
  const project = `/api/v1/projects/${name}`;
  const scriptFile = "episode_1.json";
  await post(request, "/api/v1/onboarding/seen", {});
  await post(request, "/api/v1/projects", { name, title: name, content_mode: "narration", generation_mode: "storyboard" });
  await post(request, `${project}/episodes`, { title: "第 1 集", source_text: "雨停了。" });
  await post(request, `${project}/episodes/1/blank-script`);
  const script = await request.get(`${project}/scripts/${scriptFile}`);
  await expect(script).toBeOK();
  const { revision } = await script.json() as { revision: number };
  await post(request, `${project}/script-items`, { script_file: scriptFile, base_revision: revision, novel_text: "雨停了。" });

  const { stdout: ffmpegPath } = await run("uv", ["run", "--frozen", "python", "-c",
    "from lib.infra.ffmpeg import ffmpeg_executable; print(ffmpeg_executable())",
  ], { cwd: repoRoot });
  const ffmpeg = ffmpegPath.trim();
  const source = testInfo.outputPath("shot.mp4");
  await run(ffmpeg, ["-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
    "testsrc=size=160x90:rate=30:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", source]);
  const upload = await request.post(`${project}/shots/E1S01/upload/video`, {
    params: { script_file: scriptFile },
    multipart: { file: { name: "shot.mp4", mimeType: "video/mp4", buffer: await readFile(source) } },
  });
  await expect(upload).toBeOK();

  await page.goto(`/app/studio/${name}/episodes/1/edit`);
  await page.getByRole("button", { name: "按脚本建立剪辑时间线" }).click();
  const clip = page.getByTestId("edit-tracks").getByRole("button", { name: /^片段 E1S01 · 0:00/ });
  await clip.click();
  const hold = page.getByTestId("studio-inspector").getByRole("spinbutton", { name: "定格" });
  await hold.fill("0.5");
  await hold.press("Enter");
  await expect(clip).toHaveAccessibleName(/1\.5 秒/);

  await page.locator('[data-studio-mount="export"]').getByRole("button", { name: "导出", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: /^导出 ·/ });
  await dialog.getByRole("checkbox", { name: /^烧入字幕/ }).uncheck();
  await dialog.getByRole("button", { name: "渲染成片", exact: true }).click();
  const downloadButton = dialog.getByRole("button", { name: "下载", exact: true });
  await expect(downloadButton).toBeEnabled({ timeout: 15_000 });
  const [download] = await Promise.all([page.waitForEvent("download"), downloadButton.click()]);
  expect(download.suggestedFilename()).toMatch(/\.mp4$/);
  const exported = testInfo.outputPath("final-cut.mp4");
  await download.saveAs(exported);

  // Decode the downloaded video and check that the saved half-second hold made it into the final cut.
  const { stdout: progress } = await run(ffmpeg, ["-nostdin", "-loglevel", "error", "-xerror", "-i", exported,
    "-map", "0:v:0", "-progress", "pipe:1", "-f", "null", "-",
  ]);
  const timestamps = [...progress.matchAll(/^out_time_us=(\d+)$/gm)];
  expect(Number(timestamps.at(-1)?.[1]) / 1_000_000).toBeCloseTo(1.5, 1);
});
