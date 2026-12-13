import type { EpisodeMeta } from "@/types";

type OrderedEpisode = Pick<EpisodeMeta, "episode">;

export function episodeMoveCheck(
  episodes: readonly OrderedEpisode[],
  episode: number,
  after: number | null,
): "ok" | "noop" {
  const from = episodes.findIndex((entry) => entry.episode === episode);
  if (from < 0 || after === episode) return "noop";
  const rest = episodes.filter((entry) => entry.episode !== episode);
  const at = after === null ? 0 : rest.findIndex((entry) => entry.episode === after) + 1;
  if ((after !== null && at === 0) || at === from) return "noop";
  return "ok";
}
