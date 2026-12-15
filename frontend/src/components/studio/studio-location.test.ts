import { describe, expect, it } from "vitest";
import {
  buildStudioPath,
  parseStudioLocation,
  resolveStudioFocus,
  switchEpisode,
  switchStage,
  type StudioLocation,
} from "./studio-location";
import { useStudioStore } from "./studio-store";

function at(href: string): StudioLocation {
  const [path, search = ""] = href.split("?");
  const location = parseStudioLocation(path, search);
  if (!location) throw new Error(`not a studio path: ${href}`);
  return location;
}

describe("新工作台地址", () => {
  it("地址与位置往返一致，深链可恢复阶段、集、对象与会话", () => {
    for (const href of [
      "/app/studio/%E9%9B%A8%E5%A4%9C",
      "/app/studio/demo/episodes/3/shots?shot=E3S02&session=s-1",
      "/app/studio/demo/assets?asset=character%3A%E6%9E%97%E5%A4%95",
      "/app/studio/demo/episodes/2/edit?tl=main&clip=c-9",
      "/app/studio/demo/source",
      "/app/studio/demo/settings?tab=style",
      "/app/studio/demo/settings?tab=memory&file=past+scene.md&session=s-1",
    ]) {
      expect(buildStudioPath(at(href))).toBe(href);
    }
    expect(parseStudioLocation("/app/studio/demo/episodes/0/shots", "")).toBeNull();
    expect(parseStudioLocation("/app/studio/demo/episodes/1/storyboard", "")).toBeNull();
  });

  it("切集保留阶段与会话，清掉选中对象；切阶段只保留属于该阶段的对象", () => {
    const shot = at("/app/studio/demo/episodes/1/shots?shot=E1S02&session=s-1");
    expect(buildStudioPath(switchEpisode(shot, 2))).toBe("/app/studio/demo/episodes/2/shots?session=s-1");
    const asset = at("/app/studio/demo/assets?asset=scene%3A%E8%8C%B6%E9%A6%86");
    expect(buildStudioPath(switchEpisode(asset, 4))).toBe("/app/studio/demo/episodes/4/script");
    expect(switchStage(shot, "edit").selection).toBeNull();
  });

  it("定位目标按稳定 ID 落到对应阶段", () => {
    const current = at("/app/studio/demo/episodes/1/script");
    const href = (target: Parameters<typeof resolveStudioFocus>[0]) => buildStudioPath(resolveStudioFocus(target, current));
    expect(href({ kind: "shot", episode_id: 3, shot_id: "E3S04", shot_number: "04" })).toBe(
      "/app/studio/demo/episodes/3/shots?shot=E3S04",
    );
    expect(href({ kind: "asset", asset_type: "prop", asset_id: "怀表" })).toBe(
      "/app/studio/demo/assets?asset=prop%3A%E6%80%80%E8%A1%A8",
    );
    expect(href({ kind: "clip", episode_id: 2, timeline_id: "main", clip_id: "c-1" })).toBe(
      "/app/studio/demo/episodes/2/edit?tl=main&clip=c-1",
    );
  });

  it("项目设置定位造型时保留规范键且无需首集", () => {
    const settings = at("/app/studio/demo/settings?tab=style");
    const target = { kind: "asset", asset_type: "character", asset_id: "阿岚/战斗装" } as const;
    const pending = at(buildStudioPath(resolveStudioFocus(target, settings)));
    expect(pending).toMatchObject({ view: "assets", episode: null, selection: target });
  });

  it("旧分集资产书签保留选中对象和会话，返回点使用原集号", () => {
    const location = at("/app/studio/demo/episodes/7/assets?asset=prop%3Aclock&session=s-1");
    expect(buildStudioPath(location)).toBe("/app/studio/demo/assets?asset=prop%3Aclock&session=s-1");
    expect(location.legacyAssetEpisode).toBe(7);
  });

  it("同一会话的审批地址可区分，重新打开会话时清空审批", () => {
    const current = at("/app/studio/demo/episodes/1/script?session=s-9");
    for (const approval_id of ["a-1", "a-2"]) {
      const focused = resolveStudioFocus({ kind: "approval", session_id: "s-9", approval_id }, current);
      const restored = at(buildStudioPath(focused));
      expect(restored).toEqual({ ...current, approvalId: approval_id });
      expect(resolveStudioFocus({ kind: "session", session_id: "s-9" }, restored)).toEqual(current);
    }
    expect(at("/app/studio/demo?approval=a-1").approvalId).toBeNull();
  });
});

describe("返回原处", () => {
  it("定位时保存视图状态，返回时整体恢复且不影响之后的状态", () => {
    const store = useStudioStore.getState();
    store.enterProject("demo");
    store.setViewState("shots.filter", { status: "failed" });
    store.pushReturnPoint("/app/studio/demo/episodes/1/shots?shot=E1S02");
    store.setViewState("shots.filter", null);

    const point = useStudioStore.getState().popReturnPoint();
    expect(point?.href).toBe("/app/studio/demo/episodes/1/shots?shot=E1S02");
    expect(useStudioStore.getState().viewState["shots.filter"]).toEqual({ status: "failed" });
    expect(useStudioStore.getState().returnStack).toEqual([]);

    store.pushReturnPoint("/app/studio/demo/episodes/1/script");
    useStudioStore.getState().enterProject("other");
    expect(useStudioStore.getState().returnStack).toEqual([]);
  });
});
