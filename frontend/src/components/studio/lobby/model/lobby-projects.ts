import type { LobbyPipeline, ProjectSummary } from "@/types";

export type LobbyFilter = "all" | LobbyPipeline["state"];
export type LobbySort = "recent" | "title" | "oldest";

/** 先在完整列表消歧，再按原始标题匹配。时间顺序来自服务端。 */
export function lobbyProjects(
  projects: ProjectSummary[], query: string, filter: LobbyFilter, sort: LobbySort,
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
  const q = query.trim().toLocaleLowerCase();
  const hero = !q && filter === "all" ? projects[0] : undefined;
  const cards = projects.filter(project => project !== hero &&
    (filter === "all" || project.status.pipeline?.state === filter) &&
    (!q || titles.get(project.name)?.toLocaleLowerCase().includes(q)));
  if (sort === "oldest") cards.reverse();
  if (sort === "title") cards.sort((a, b) => titleOf(a).localeCompare(titleOf(b)));
  for (const [name, title] of titles) {
    if ((counts.get(title) ?? 0) > 1) titles.set(name, disambiguate(title, name));
  }
  return { labels: titles, hero, cards, episodeOrders };
}
