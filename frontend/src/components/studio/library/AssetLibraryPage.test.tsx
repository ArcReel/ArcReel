import * as viewport from "@/hooks/useIsMobile";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import type { Asset, AssetListPage } from "@/types/assets/asset";
import { AssetLibraryPage } from "./AssetLibraryPage";

function makeAsset(overrides: Partial<Asset> = {}): Asset {
  return {
    id: "a1",
    type: "character",
    name: "王小明",
    description: "白衣少年",
    voice_style: "清亮少年音",
    image_path: null,
    audio_path: null,
    source_project: "demo",
    updated_at: "2026-09-01T08:00:00Z",
    derivatives: [],
    ...overrides,
  };
}

function page(items: Asset[], overrides: Partial<AssetListPage> = {}): AssetListPage {
  return { items, total: items.length, counts: { character: items.length, scene: 0, prop: 0 }, ...overrides };
}

/** jsdom 没有 IntersectionObserver：记下观察者，由用例模拟哨兵进入可视区。 */
class FakeIntersectionObserver {
  static instances: FakeIntersectionObserver[] = [];
  readonly callback: IntersectionObserverCallback;
  connected = true;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    FakeIntersectionObserver.instances.push(this);
  }
  observe() {}
  disconnect() {
    this.connected = false;
  }
  static reachBottom() {
    for (const observer of FakeIntersectionObserver.instances.filter((o) => o.connected)) {
      observer.callback([{ isIntersecting: true } as IntersectionObserverEntry], observer as unknown as IntersectionObserver);
    }
  }
}

async function reachBottomWhenArmed() {
  await waitFor(() => expect(FakeIntersectionObserver.instances.some((o) => o.connected)).toBe(true));
  act(() => FakeIntersectionObserver.reachBottom());
}

function renderPage(path = "/app/assets") {
  const location = memoryLocation({ path, record: true });
  const { unmount } = render(
    <Router hook={location.hook} searchHook={location.searchHook}>
      <LeaveGuardProvider>
        <AssetLibraryPage />
      </LeaveGuardProvider>
    </Router>,
  );
  return { ...location, unmount };
}

// 每条用例要渲染一到两页（60–121 张）卡片，jsdom 里单次渲染就要数百毫秒到数秒，
// 机器负载高时默认 5 秒的上限不够；真正卡住的用例仍会在 15 秒时失败。
describe("AssetLibraryPage", { timeout: 15_000 }, () => {
  beforeEach(() => {
    FakeIntersectionObserver.instances = [];
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("shows scene variant counts and landscape sheets in the library", async () => {
    const scene = makeAsset({ type: "scene", name: "客厅", image_path: "global_assets/scene/living.png", derivatives: [
      { name: "夜景", description: "月光", image_path: "global_assets/scene/night.png" },
      { name: "反打", description: "", image_path: null },
    ] });
    vi.spyOn(API, "listAssets").mockResolvedValue(page([scene], { counts: { character: 0, scene: 1, prop: 0 } }));
    renderPage();
    expect(await screen.findByText("2 个变体")).toBeVisible();
    const cardImg = document.querySelector("article img");
    expect(cardImg).toHaveAttribute("src", expect.stringContaining("/api/v1/global-assets/scene/living.png?"));
    expect(cardImg).toHaveAttribute("src", expect.stringContaining("w=320"));
    await userEvent.click(screen.getByRole("button", { name: "客厅" }));
    expect(await screen.findByText("变体（2）")).toBeVisible();
    expect(screen.getByText("还没有变体设定图")).toBeVisible();
    const inspectorPreview = screen.getByRole("img", { name: "「客厅」的设定图" });
    expect(inspectorPreview).toHaveAttribute("src", expect.stringContaining("w=1280"));
    const thumb = screen.getByRole("img", { name: "变体「夜景」的设定图" });
    expect(thumb).toHaveAttribute("src", expect.stringContaining("w=320"));
    expect(thumb.parentElement).toHaveStyle({ aspectRatio: "16 / 9" });
  });

  it("uses 320px thumbnails for character views and preserves full resolution in the zoom dialog", async () => {
    const hero = makeAsset({
      id: "hero",
      name: "阿岚",
      image_path: "global_assets/character/hero.png",
      views: { closeup: "global_assets/character/hero_closeup.png" },
    });
    vi.spyOn(API, "listAssets").mockResolvedValue(page([hero]));
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "阿岚" }));
    const viewImg = await screen.findByRole("img", { name: "正脸特写" });
    expect(viewImg).toHaveAttribute("src", expect.stringContaining("/api/v1/global-assets/character/hero_closeup.png?"));
    expect(viewImg).toHaveAttribute("src", expect.stringContaining("w=320"));
    await user.click(viewImg.closest("button")!);
    const dialog = await screen.findByRole("dialog");
    const fullImg = within(dialog).getByRole("img", { name: "正脸特写" });
    expect(fullImg).toHaveAttribute("src", expect.stringContaining("/api/v1/global-assets/character/hero_closeup.png?fp="));
    expect(fullImg.getAttribute("src")).not.toContain("w=");
  });

  it("opens a mobile inspector and guards unsaved changes when dismissing the sheet", async () => {
    vi.spyOn(viewport, "useIsMobile").mockReturnValue(true);
    vi.spyOn(API, "listAssets").mockResolvedValue(page([makeAsset()]));
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "王小明" }));
    const sheet = await screen.findByRole("dialog", { name: "「王小明」的详情" });
    await user.type(within(sheet).getByLabelText("描述"), "修改");
    await user.keyboard("{Escape}");
    const confirm = await screen.findByRole("alertdialog");
    await user.click(within(confirm).getByRole("button", { name: "放弃修改" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByRole("button", { name: "王小明" })).toBeVisible();
  });

  it("restores the asset grid immediately and refreshes it on return", async () => {
    vi.spyOn(API, "listAssets")
      .mockResolvedValueOnce(page([makeAsset()]))
      .mockResolvedValueOnce(page([makeAsset({ name: "小明" })]));
    const first = renderPage();
    await screen.findByRole("button", { name: "王小明" });
    first.unmount();

    renderPage();
    expect(screen.getByRole("button", { name: "王小明" })).toBeVisible();
    expect(screen.queryByRole("status", { name: "加载中…" })).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "小明" })).toBeVisible();
  });

  it("does not bring a deleted asset back when switching to a previously loaded tab", async () => {
    const refresh = createDeferred<AssetListPage>();
    vi.spyOn(API, "listAssets")
      .mockResolvedValueOnce(page([makeAsset()]))
      .mockResolvedValueOnce(page([makeAsset()]))
      .mockReturnValueOnce(refresh.promise);
    vi.spyOn(API, "deleteAsset").mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderPage("/app/assets?tab=character");
    await screen.findByText("王小明");
    await user.click(screen.getByRole("button", { name: "全部" }));
    await user.click(await screen.findByRole("button", { name: "「王小明」的更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog");
    dialog.getAnimations = () => [];
    const confirm = within(dialog).getByRole("button", { name: "删除" });
    await act(async () => { fireEvent.click(confirm); });
    expect(dialog).toHaveAttribute("inert");
    expect(confirm).toBeDisabled();
    fireEvent.click(confirm);
    expect(API.deleteAsset).toHaveBeenCalledExactlyOnceWith("a1");
    await screen.findByText("资产库还没有资产");

    await user.click(screen.getByRole("button", { name: "角色" }));
    expect(screen.queryByText("王小明")).not.toBeInTheDocument();
    await act(async () => refresh.resolve(page([])));
    expect(await screen.findByText("还没有角色资产")).toBeVisible();
  });

  it("evicts the current cache entry when a deletion settles after unmount", async () => {
    const deletion = createDeferred<void>();
    const refresh = createDeferred<AssetListPage>();
    vi.spyOn(API, "listAssets")
      .mockResolvedValueOnce(page([makeAsset()]))
      .mockReturnValueOnce(refresh.promise);
    vi.spyOn(API, "deleteAsset").mockReturnValueOnce(deletion.promise);
    const user = userEvent.setup();
    const first = renderPage();
    await screen.findByText("王小明");
    await user.click(await screen.findByRole("button", { name: "「王小明」的更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "删除" }));
    await user.click(await screen.findByRole("button", { name: "删除" }));
    first.unmount();

    await act(async () => deletion.resolve(undefined));
    renderPage();
    expect(screen.queryByText("王小明")).not.toBeInTheDocument();
    await act(async () => refresh.resolve(page([])));
    expect(await screen.findByText("资产库还没有资产")).toBeVisible();
  });

  it("finishes pagination after duplicate rows caused by a concurrent front insert", async () => {
    const initial = Array.from({ length: 60 }, (_, i) => makeAsset({ id: `a${i}`, name: `角色${i}` }));
    initial.push(makeAsset({ id: "s1", type: "scene", name: "山谷" }));
    let database = initial;
    const listSpy = vi.spyOn(API, "listAssets").mockImplementation(async (params) => {
      const offset = params?.offset ?? 0;
      return page(database.slice(offset, offset + 60), { total: database.length });
    });
    renderPage();
    await screen.findByRole("button", { name: "角色59" });
    database = [makeAsset({ id: "new", name: "新角色" }), ...initial];
    await reachBottomWhenArmed();
    const scenes = within(await screen.findByRole("region", { name: "场景" }));
    expect(scenes.getByRole("button", { name: "山谷" })).toBeInTheDocument();
    expect(listSpy.mock.calls[0][0]?.type).toBeUndefined();
    expect(screen.getAllByRole("button", { name: "角色59" })).toHaveLength(1);
    act(() => FakeIntersectionObserver.reachBottom());
    expect(listSpy).toHaveBeenCalledTimes(2);
  });

  it("reloads the next page from the shifted position when an asset is created while it is loading", async () => {
    const initial = Array.from({ length: 121 }, (_, i) => makeAsset({ id: `a${i}`, name: `角色${i}` }));
    const created = makeAsset({ id: "new", name: "新场景", type: "scene" });
    let database = initial;
    const pending = createDeferred<void>();
    const started = createDeferred<void>();
    const listSpy = vi.spyOn(API, "listAssets").mockImplementation(async (params) => {
      const offset = params?.offset ?? 0;
      if (offset === 60 && database === initial) {
        started.resolve();
        await pending.promise;
      }
      return page(database.slice(offset, offset + 60), { total: database.length });
    });
    const create = vi.spyOn(API, "createAsset").mockImplementation(async () => {
      database = [created, ...initial];
      return { asset: created };
    });
    renderPage();
    await screen.findByText("角色59");
    await reachBottomWhenArmed();
    await act(() => started.promise);

    fireEvent.click(screen.getAllByText("新增资产")[0]);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "场景" }));
    fireEvent.change(within(dialog).getByLabelText("名称"), { target: { value: "新场景" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "创建" }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ type: "scene" }));
    await screen.findByText("新场景");
    await act(async () => pending.resolve());
    await reachBottomWhenArmed();
    await screen.findByText("角色119");
    await reachBottomWhenArmed();

    expect(await screen.findByText("角色120")).toBeInTheDocument();
    expect(listSpy.mock.calls.map(([params]) => params?.offset)).toEqual([0, 60, 61, 121]);
  });

  it("shows the matching category while refreshing and replaces it with the latest results", async () => {
    const refresh = createDeferred<AssetListPage>();
    const scene = makeAsset({ id: "s1", type: "scene", name: "山谷" });
    vi.spyOn(API, "listAssets")
      .mockResolvedValueOnce(page([makeAsset()]))
      .mockResolvedValueOnce(page([scene]))
      .mockReturnValueOnce(refresh.promise);
    renderPage("/app/assets?tab=character");
    await screen.findByText("王小明");
    fireEvent.click(screen.getByRole("button", { name: "场景" }));
    await screen.findByText("山谷");
    fireEvent.click(screen.getByRole("button", { name: "角色" }));
    expect(screen.getByText("王小明")).toBeInTheDocument();
    expect(screen.queryByText("山谷")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "王小明" }));
    fireEvent.change(screen.getByLabelText("描述"), { target: { value: "未保存" } });
    await act(async () => refresh.resolve(page([makeAsset({ id: "a2", name: "王明" })])));
    expect(await screen.findByText("王明")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "王小明" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "描述" })).toHaveValue("未保存");
  });

  it("keeps an external search navigation instead of rewriting it with stale input", async () => {
    vi.spyOn(API, "listAssets").mockResolvedValue(page([]));
    const location = renderPage("/app/assets?q=王");
    await screen.findByText("没有名称包含「王」的资产");
    act(() => location.navigate("/app/assets?q=庙"));
    expect(await screen.findByText("没有名称包含「庙」的资产")).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "按名称搜索资产" })).toHaveValue("庙");
    expect(location.history?.at(-1)).toBe("/app/assets?q=庙");
  });

  it("waits for image uploads before closing inline edits and disables saving during upload", async () => {
    const user = userEvent.setup();
    const asset = makeAsset({ source_project: null });
    const pending = createDeferred<{ asset: Asset }>();
    vi.spyOn(API, "listAssets").mockResolvedValue(page([asset]));
    vi.spyOn(API, "replaceAssetImage").mockReturnValue(pending.promise);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "王小明" }));
    expect(screen.queryByText("来源项目")).not.toBeInTheDocument();
    await user.upload(screen.getByLabelText("上传图片"), new File(["image"], "new.png", { type: "image/png" }));
    await user.type(screen.getByLabelText("描述"), "修改");
    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "上传图片" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "关闭检查器" }));
    expect(screen.getByLabelText("描述")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    await act(async () => pending.resolve({ asset: { ...asset, image_path: "new.png" } }));
    const confirm = await screen.findByRole("alertdialog");
    await user.click(within(confirm).getByRole("button", { name: "放弃修改" }));
    await waitFor(() => expect(screen.queryByRole("complementary")).not.toBeInTheDocument());
    expect(screen.queryByLabelText("描述")).not.toBeInTheDocument();
  });
});
