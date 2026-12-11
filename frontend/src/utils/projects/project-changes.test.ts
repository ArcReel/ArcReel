import { afterAll, beforeAll, describe, expect, it } from "vitest";
import i18n from "@/i18n";
import type { ProjectChange } from "@/types";
import {
  formatGroupedDeferredText,
  formatGroupedNotificationText,
  groupChangesByType,
  type EventsT,
} from "./project-changes";

let t: EventsT;

beforeAll(async () => {
  await i18n.loadNamespaces("events");
  t = i18n.getFixedT("zh", "events");
});

afterAll(async () => {
  await i18n.changeLanguage("zh");
});

const SCRIPTS = {
  "episode_1.json": { episode: 1, segments: [{ segment_id: "E1S02" }, { segment_id: "E1S01" }] },
  "episode_3.json": { episode: 3, segments: [{ segment_id: "E3S01" }, { segment_id: "E3S04" }] },
  "episode_7.json": {
    episode: 7,
    segments: [{ segment_id: "E7S01" }, { segment_id: "E7S03" }, { segment_id: "E7S02" }],
  },
};

function makeChange(overrides: Partial<ProjectChange> = {}): ProjectChange {
  return {
    entity_type: "character",
    action: "created",
    entity_id: "张三",
    label: "角色「张三」",
    label_key: "named_entity_character",
    label_params: { id: "张三" },
    important: true,
    focus: null,
    ...overrides,
  };
}

function namedCharacter(name: string): ProjectChange {
  return makeChange({
    entity_id: name,
    label: `角色「${name}」`,
    label_params: { id: name },
  });
}

describe("project-changes utils", () => {

  it("groups changes by entity_type and action", () => {
    const groups = groupChangesByType([
      namedCharacter("张三"),
      namedCharacter("李四"),
      makeChange({
        entity_type: "prop",
        entity_id: "玉佩",
        label: "道具「玉佩」",
        label_key: "named_entity_prop",
        label_params: { id: "玉佩" },
      }),
      makeChange({
        entity_type: "character",
        action: "updated",
        entity_id: "王五",
        label: "角色「王五」",
        label_params: { id: "王五" },
      }),
    ]);

    expect(groups).toHaveLength(3);
    expect(groups[0]).toMatchObject({
      key: "character:created",
      changes: [expect.objectContaining({ entity_id: "张三" }), expect.objectContaining({ entity_id: "李四" })],
    });
    expect(groups[1].key).toBe("prop:created");
    expect(groups[2].key).toBe("character:updated");
  });

  it("keeps asset names that look like episode item ids", () => {
    const ledger = [{ episode: 3, title: "山门" }];
    const [group] = groupChangesByType([
      makeChange({ entity_id: "E3S01", label: "角色「E3S01」", label_params: { id: "E3S01" } }),
    ]);

    expect(formatGroupedNotificationText(group, t, ledger)).toContain("角色「E3S01」");
  });

  it("names episodes by title and episode items by their current position instead of ids", () => {
    const ledger = [
      { episode: 7, title: "山门" },
      { episode: 3, title: "" },
    ];
    const [single] = groupChangesByType([
      makeChange({
        entity_type: "segment",
        action: "storyboard_ready",
        entity_id: "E7S02",
        label: "分镜「E7S02」",
        label_key: "skeleton_segments",
        label_params: { id: "E7S02" },
      }),
    ]);
    const [grouped] = groupChangesByType(
      ["E7S01", "E3S04"].map((id) =>
        makeChange({
          entity_type: "segment",
          action: "video_ready",
          entity_id: id,
          label: `分镜「${id}」`,
          label_key: "skeleton_segments",
          label_params: { id },
        }),
      ),
    );

    const [removed] = groupChangesByType([
      makeChange({
        entity_type: "segment",
        action: "storyboard_ready",
        entity_id: "E7S09",
        label: "分镜「E7S09」",
        label_key: "skeleton_segments",
        label_params: { id: "E7S09" },
      }),
    ]);

    expect(formatGroupedNotificationText(single, t, ledger, SCRIPTS)).toBe("分镜「山门 · 3」的分镜图已生成");
    expect(formatGroupedNotificationText(grouped, t, ledger, SCRIPTS)).toContain("山门 · 1、第 2 集 · 2");
    expect(formatGroupedNotificationText(removed, t, ledger, SCRIPTS)).toBe("分镜「山门 · 已删除」的分镜图已生成");
  });

  it.each([
    ["en", 'Character "hero" created', "Generated 2 storyboard images: Untitled episode · 2, Untitled episode · 1"],
    ["vi", 'Đã tạo Nhân vật "hero"', "Đã tạo 2 ảnh phân cảnh: Tập chưa đặt tên · 2, Tập chưa đặt tên · 1"],
  ])(
    "renders every notification sentence in %s without Chinese leftovers",
    async (language, expectedSingle, expectedGroup) => {
      await i18n.changeLanguage(language);
      await i18n.loadNamespaces("events");
      const localized = i18n.getFixedT(null, "events");

      const groups = groupChangesByType([
        makeChange({ entity_id: "hero", label_params: { id: "hero" } }),
        makeChange({
          entity_type: "grid",
          action: "grid_ready",
          entity_id: "E1G01",
          label: "多宫格分镜「E1G01」",
          label_key: "grid",
          label_params: { id: "E1G01" },
        }),
        ...["E1S01", "E1S02"].map((id) =>
          makeChange({
            entity_type: "segment",
            action: "storyboard_ready",
            entity_id: id,
            label: `分镜「${id}」`,
            label_key: "skeleton_segments",
            label_params: { id },
          }),
        ),
        makeChange({
          entity_type: "episode",
          action: "created",
          entity_id: "1",
          label: "第 1 集",
          label_key: "episode",
          label_params: { episode: 1 },
        }),
      ]);

      const rendered = groups.flatMap((group) => [
        formatGroupedNotificationText(group, localized, [], SCRIPTS),
        formatGroupedDeferredText(group, localized, [], SCRIPTS),
      ]);

      expect(rendered).toHaveLength(8);
      expect(rendered[0]).toBe(expectedSingle);
      expect(rendered[4]).toBe(expectedGroup);
      for (const text of rendered) {
        expect(text).not.toMatch(/[一-鿿]/);
      }

      await i18n.changeLanguage("zh");
    },
  );
});
