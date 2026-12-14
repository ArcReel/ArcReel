import { ROUTE_APP, ROUTE_APP_PROJECTS, ROUTE_APP_STUDIO } from "@/app-routes";

export function parseSeconds(value: string | null): number | null {
  if (value === null || !/^\d+(\.\d+)?$/.test(value)) return null;
  const seconds = Number(value);
  return Number.isFinite(seconds) ? seconds : null;
}

/** 书签、会话正文与标签页保存的回程共用同一套旧地址转换。 */
function studioPath(url: URL): string {
  const [, , , project, segment, episode] = url.pathname.split("/");
  const section = segment?.toLowerCase();
  if (!project || project === "onboarding_demo") return ROUTE_APP_STUDIO;
  const root = `${ROUTE_APP_STUDIO}/${project}`;
  const params = url.searchParams;
  if (section === "settings" || section === "files") {
    if (section === "files") params.set("tab", "files");
    if (params.get("tab") === "agent") params.set("tab", "memory");
    return `${root}/settings`;
  }
  if (["characters", "scenes", "props", "products"].includes(section)) return `${root}/assets`;
  if (section !== "episodes" || !episode) return root;

  const view = params.get("view");
  const unit = params.get("unit");
  params.delete("view");
  params.delete("unit");
  const path = `${root}/episodes/${episode}`;
  if (view === "edit" || params.has("tl")) {
    // Studio 的普通片段选择也写入 tl 和 clip。旧链接没有时间点时仍要明确请求审片定位。
    if (params.get("tl") && params.get("clip") && parseSeconds(params.get("t")) === null) params.set("preview", "clip");
    return `${path}/edit`;
  }
  if (unit) {
    params.set("shot", unit);
    params.set("preview", "video");
  }
  if (params.has("asset")) return `${path}/assets`;
  const shots = params.has("shot") || view === "board" || view === "grid";
  return `${path}/${shots ? "shots" : "script"}`;
}

export function parseAppLink(href: string, origin: string): string | null {
  let url: URL;
  try {
    url = new URL(href, origin);
  } catch {
    return null;
  }
  if (url.origin !== origin) return null;
  const path = url.pathname.toLowerCase();
  if (path !== ROUTE_APP && !path.startsWith(`${ROUTE_APP}/`)) return null;
  if (path === ROUTE_APP_PROJECTS || path.startsWith(`${ROUTE_APP_PROJECTS}/`)) {
    url.pathname = studioPath(url);
  }
  return `${url.pathname}${url.search}${url.hash}`;
}
