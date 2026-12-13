import { beforeEach, describe, expect, it, vi, afterEach } from "vitest";
import { useReferenceVideoStore } from "./reference-video-store";
import { API } from "@/api";
import { makeReferenceUnitCapability } from "@/test/factories";
import type { ReferenceVideoUnit, UnitGeneratedAssets } from "@/types";

function mkUnit(
  id: string,
  overrides: Partial<ReferenceVideoUnit> = {},
): ReferenceVideoUnit & { generated_assets: UnitGeneratedAssets } {
  return {
    unit_id: id,
    text: "x",
    duration_seconds: 3,
    note: null,
    generated_assets: {
      storyboard_image: null,
      storyboard_last_image: null,
      grid_id: null,
      grid_cell_index: null,
      video_clip: null,
      video_uri: null,
      status: "pending",
      video_generated_at: null,
    },
    ...overrides,
  };
}


describe("reference-video-store", () => {
  beforeEach(() => {
    useReferenceVideoStore.setState({
      revisions: {},
      unitsByEpisode: {},
      unitCapabilitiesByEpisode: {},
      selectedUnitId: null,
      loading: false,
      error: null,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loadUnits 丢弃迟到响应，不让旧结果盖住新结果", async () => {
    const releases: Array<(units: ReferenceVideoUnit[]) => void> = [];
    vi.spyOn(API, "listReferenceVideoUnits").mockImplementation(
      () => new Promise((resolve) => releases.push((units) => resolve({ units, unit_capabilities: {} }))),
    );

    const first = useReferenceVideoStore.getState().loadUnits("proj", 1);
    const second = useReferenceVideoStore.getState().loadUnits("proj", 1);
    releases[1]([mkUnit("E1U1", { generated_assets: { ...mkUnit("E1U1").generated_assets, video_clip: "v.mp4" } })]);
    releases[0]([mkUnit("E1U1")]);
    await Promise.all([first, second]);

    const units = useReferenceVideoStore.getState().unitsByEpisode["proj::1"];
    expect(units?.[0].generated_assets?.video_clip).toBe("v.mp4");
  });

  it("迟到的加载不撤销加载期间落定的增删改排序", async () => {
    const releases: Array<(units: ReferenceVideoUnit[]) => void> = [];
    vi.spyOn(API, "listReferenceVideoUnits").mockImplementation(
      () => new Promise((resolve) => releases.push((units) => resolve({ units, unit_capabilities: {} }))),
    );
    useReferenceVideoStore.setState({
      unitCapabilitiesByEpisode: { "proj::1": { E1U1: makeReferenceUnitCapability("E1U1") } },
    });
    const added = makeReferenceUnitCapability("E1U9");
    const changed = makeReferenceUnitCapability("E1U1", { unregistered_references: ["旅店"] });
    vi.spyOn(API, "addReferenceVideoUnit").mockResolvedValueOnce({
      unit: mkUnit("E1U9"),
      units: [mkUnit("E1U9"), mkUnit("E1U1", { text: "@[旅店] 空镜" })],
      edit_result: { script: "episode_1.json", before_revision: 4, revision: 5 },
      unit_capability: added,
      unit_capabilities: { E1U1: changed, E1U9: added },
    });

    const load = useReferenceVideoStore.getState().loadUnits("proj", 1);
    await useReferenceVideoStore.getState().addUnit("proj", 1, { base_revision: 3, prompt: "p" });
    releases[0]([mkUnit("E1U1")]);
    await load;

    const state = useReferenceVideoStore.getState();
    expect(state.unitsByEpisode["proj::1"]).toMatchObject([{ unit_id: "E1U9" }, { unit_id: "E1U1", text: "@[旅店] 空镜" }]);
    expect(state.revisions["proj::1"]).toBe(5);
    expect(state.unitCapabilitiesByEpisode["proj::1"].E1U1.unregistered_references).toEqual(["旅店"]);
    expect(state.loading).toBe(false);
  });

  it("loadUnits 的迟到失败不覆盖已接管请求写入的数据", async () => {
    const releases: Array<{ resolve: (units: ReferenceVideoUnit[]) => void; reject: (e: Error) => void }> = [];
    vi.spyOn(API, "listReferenceVideoUnits").mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          releases.push({ resolve: (units) => resolve({ units, unit_capabilities: {} }), reject });
        }),
    );

    const first = useReferenceVideoStore.getState().loadUnits("proj", 1);
    const second = useReferenceVideoStore.getState().loadUnits("proj", 1);
    releases[1].resolve([mkUnit("E1U1")]);
    releases[0].reject(new Error("boom"));
    await Promise.all([first, second]);

    const state = useReferenceVideoStore.getState();
    expect(state.unitsByEpisode["proj::1"]).toHaveLength(1);
    expect(state.error).toBeNull();
  });

  it("isolates cache across projects with the same episode number", async () => {
    vi.spyOn(API, "listReferenceVideoUnits")
      .mockResolvedValueOnce({ units: [mkUnit("A-E1-U1")], unit_capabilities: {} })
      .mockResolvedValueOnce({ units: [mkUnit("B-E1-U1")], unit_capabilities: {} });

    await useReferenceVideoStore.getState().loadUnits("projA", 1);
    await useReferenceVideoStore.getState().loadUnits("projB", 1);

    const state = useReferenceVideoStore.getState();
    expect(state.unitsByEpisode["projA::1"].map((u) => u.unit_id)).toEqual(["A-E1-U1"]);
    expect(state.unitsByEpisode["projB::1"].map((u) => u.unit_id)).toEqual(["B-E1-U1"]);
  });
});
