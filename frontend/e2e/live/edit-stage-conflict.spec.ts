import { expect, test, type APIRequestContext } from "@playwright/test";

async function post<T = unknown>(request: APIRequestContext, path: string, data?: unknown): Promise<T> {
  const result = await request.post(path, { data });
  expect(result.ok(), await result.text()).toBe(true);
  return await result.json() as T;
}

test("剪辑舞台：另一处先保存时整批留作草稿且不能导出，在最新修订上重做只再提交一次", async ({ page, request }) => {
  const name = "live-edit-conflict";
  const project = `/api/v1/projects/${name}`;
  await post(request, "/api/v1/onboarding/seen", {});
  await post(request, "/api/v1/projects", { name, title: name, content_mode: "narration", generation_mode: "storyboard" });
  await post(request, `${project}/episodes`, { title: "第 1 集", source_text: "雨停了。" });
  await post(request, `${project}/episodes/1/blank-script`);
  const { revision } = await (await request.get(`${project}/scripts/episode_1.json`)).json() as { revision: number };
  await post(request, `${project}/script-items`, { script_file: "episode_1.json", base_revision: revision, novel_text: "雨停了。" });
  const created = await post<{ timeline: { id: string }; revision: number }>(
    request, `${project}/episodes/1/edit-timelines`, { from: "script", name: "初剪" },
  );
  const timeline = `${project}/edit-timelines/${created.timeline.id}`;

  // 断开事件流，让页面停在旧修订上，另一处的保存只能由提交时的基线检查发现
  await page.route(`**${project}/events/stream*`, (route) => route.abort());
  const posts: number[] = [];
  page.on("response", (response) => {
    if (response.request().method() === "POST" && new URL(response.url()).pathname === `${timeline}/edit`) posts.push(response.status());
  });
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${created.timeline.id}&clip=c1`);
  const exportButton = page.locator('[data-studio-mount="export"] button');
  await expect(exportButton).toBeEnabled();

  await post(request, `${timeline}/edit`, {
    base_revision: created.revision, summary: "外部调音量", operations: [{ op: "set_volume", clip: "c1", volume: 0.5 }],
  });
  const hold = page.getByTestId("studio-inspector").getByRole("spinbutton", { name: "定格" });
  await hold.fill("0.5");
  await hold.press("Enter");
  await expect(page.getByTestId("edit-draft")).toBeVisible();
  await expect(exportButton).toBeDisabled();
  expect(posts).toEqual([409]);

  await page.getByRole("button", { name: "在最新修订上重做" }).click();
  await expect(page.getByTestId("edit-draft")).toHaveCount(0);
  await expect(exportButton).toBeEnabled();
  expect(posts).toEqual([409, 200]);
  const latest = await (await request.get(timeline)).json() as { revision: number; clips: { id: string; hold: number; source_volume: number }[] };
  expect(latest.revision).toBe(created.revision + 2);
  expect(latest.clips[0]).toMatchObject({ id: "c1", hold: 0.5, source_volume: 0.5 });
});
