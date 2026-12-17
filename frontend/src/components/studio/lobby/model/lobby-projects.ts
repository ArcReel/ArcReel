import type { LobbyPipeline, ProjectSummary } from "@/types";

export type LobbyFilter = "all" | LobbyPipeline["state"];
export type LobbySort = "recent" | "title" | "oldest";

/** 顶栏与大厅都按完整列表消歧，同名项目在筛选后仍可区分。 */
export function projectIndex(
  projects: ProjectSummary[],
  titleOf: (project: ProjectSummary) => string, disambiguate: (title: string, name: string) => string,
) {
  const titles = new Map<string, string>();
  const counts = new Map<string, number>();
  const episodeOrders = new Map<string, readonly number[]>();
  for (const project of projects) {
    const title = titleOf(project);
    if (project.status.pipeline) episodeOrders.set(project.name, project.status.pipeline.episode_order);
    titles.set(project.name, title);
    counts.set(title, (counts.get(title) ?? 0) + 1);
  }
  const labels = new Map(titles);
  for (const [name, title] of titles) {
    if ((counts.get(title) ?? 0) > 1) labels.set(name, disambiguate(title, name));
  }
  return { labels, titles, episodeOrders };
}

/** 只按原始标题匹配。时间顺序来自服务端。 */
export function lobbyProjects(
  projects: ProjectSummary[], titles: ReadonlyMap<string, string>, query: string, filter: LobbyFilter, sort: LobbySort,
) {
  const q = query.trim().toLocaleLowerCase();
  const hero = !q && filter === "all" ? projects[0] : undefined;
  const cards = projects.filter(project => project !== hero &&
    (filter === "all" || project.status.pipeline?.state === filter) &&
    (!q || titles.get(project.name)?.toLocaleLowerCase().includes(q)));
  if (sort === "oldest") cards.reverse();
  if (sort === "title") cards.sort((a, b) => (titles.get(a.name) ?? "").localeCompare(titles.get(b.name) ?? ""));
  return { hero, cards };
}
