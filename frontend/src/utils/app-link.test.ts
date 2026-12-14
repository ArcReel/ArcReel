import { describe, expect, it } from "vitest";
import { buildStudioPath, parseStudioLocation } from "@/components/studio/studio-location";

import { parseAppLink, parseSeconds } from "./app-link";

const ORIGIN = "https://studio.example.com";

describe("parseAppLink", () => {
  it.each([
    "/app/studio/p/episodes/1/edit?tl=tl1&t=2.25",
    "/app/studio/p/episodes/1/shots?shot=E1S04&preview=video&t=2.25",
  ])("保留审片跳转的阶段、对象和时间 %s", (path) => {
    const url = new URL(parseAppLink(path, ORIGIN)!, ORIGIN);
    const location = parseStudioLocation(url.pathname, url.search)!;
    expect(buildStudioPath({ ...location, session: "s1" })).toBe(`${path}&session=s1`);
  });

  it.each([
    ["/app/PROJECTS/Film/EPISODES/3?view=edit&t=17.25", "/app/studio/Film/episodes/3/edit?t=17.25"],
    ["/app/projects/p/episodes/1?view=edit&tl=t1&clip=c4&t=12.5&session=s1", "/app/studio/p/episodes/1/edit?tl=t1&clip=c4&t=12.5&session=s1"],
    ["/app/projects/p/episodes/2?unit=E2U3&t=4.5", "/app/studio/p/episodes/2/shots?t=4.5&shot=E2U3&preview=video"],
    ["/app/projects/p/files", "/app/studio/p/settings?tab=files"],
    ["/app/projects/p/characters", "/app/studio/p/assets"],
    ["/app/projects/p/episodes/3?view=plan", "/app/studio/p/episodes/3/script"],
    ["/app/projects/p/settings?tab=memory&file=a%2520b", "/app/studio/p/settings?tab=memory&file=a%2520b"],
    ["/app/studio/p/episodes/3/assets?asset=prop%3A%E9%92%9F", "/app/studio/p/episodes/3/assets?asset=prop%3A%E9%92%9F"],
  ])("将会话链接 %s 定位到 %s", (path, target) => {
    expect(parseAppLink(ORIGIN + path, ORIGIN)).toBe(target);
  });

  it.each([
    "https://example.com/app/projects/demo",
    "//example.com/app/projects/demo",
    "/\\example.com/app/projects/demo",
    "/api/v1/projects/demo/export",
    "/application",
    "/app/../api/v1/projects",
    "javascript:alert(1)",
    "mailto:a@b.c",
  ])("%s 不是应用内链接", (href) => {
    expect(parseAppLink(href, ORIGIN)).toBeNull();
  });
});

describe("parseSeconds", () => {
  it.each([
    ["0", 0],
    ["12", 12],
    ["12.5", 12.5],
  ])("%s -> %s", (raw, expected) => {
    expect(parseSeconds(raw)).toBe(expected);
  });

  it.each([null, "", "abc", "-1", "1e3", "1.", ".5", "Infinity", "1,5"])("%s 视为没有写", (raw) => {
    expect(parseSeconds(raw)).toBeNull();
  });
});
