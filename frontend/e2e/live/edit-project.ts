import type { APIRequestContext, Page } from "@playwright/test";
import { post } from "./request.ts";

export async function seedEditProject(request: APIRequestContext, name: string) {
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
  return { project, created, timeline: `${project}/edit-timelines/${created.timeline.id}` };
}

export async function openEditTimeline(page: Page, name: string, timelineId: string, query = "") {
  await page.goto(`/app/studio/${name}/episodes/1/edit?tl=${timelineId}${query}`);
  // 等待实际轨道挂载，避免首个操作反复在尚未加载的工作台中查找控件。
  await page.waitForFunction(() => !!document.querySelector('[data-testid="edit-tracks"]'), undefined, { timeout: 5000 });
}
