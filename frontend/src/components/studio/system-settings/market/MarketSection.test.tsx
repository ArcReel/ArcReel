import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import "@/i18n";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { GetSystemConfigResponse, MarketEntry, MarketSourceInfo, MarketSourceListResponse } from "@/types";
import { MarketSection } from "./MarketSection";

const RECENT = new Date(Date.now() - 13 * 60_000).toISOString();

function makeSource(overrides: Partial<MarketSourceInfo> = {}): MarketSourceInfo {
  return {
    id: 1,
    kind: "official",
    display_name: "ArcReel Market",
    address: "ArcReel/arcreel-market",
    index_url: "https://raw.githubusercontent.com/ArcReel/arcreel-market/HEAD/arcreel-market.json",
    canonical_key: "github:ArcReel/arcreel-market@HEAD",
    is_enabled: true,
    position: 0,
    status: "ok",
    last_error: null,
    fetched_at: RECENT,
    created_at: RECENT,
    updated_at: RECENT,
    entry_count: 3,
    index: { name: "ArcReel Market", description: null, homepage: "https://github.com/ArcReel/arcreel-market" },
    ...overrides,
  };
}

const OFFICIAL = makeSource();
const TEAM = makeSource({
  id: 2,
  kind: "custom",
  display_name: "团队市场",
  address: "someone/market",
  canonical_key: "github:someone/market@HEAD",
  position: 1,
  status: "unreachable",
  last_error: "HTTP 404",
  entry_count: 2,
  index: { name: "团队市场", description: null, homepage: null },
});
const DISABLED = makeSource({
  id: 3,
  kind: "custom",
  display_name: "停用的源",
  address: "other/market",
  canonical_key: "github:other/market@HEAD",
  position: 2,
  is_enabled: false,
  status: "never_fetched",
  fetched_at: null,
  entry_count: 0,
  index: null,
});

function makeEntry(overrides: Partial<MarketEntry> = {}): MarketEntry {
  return {
    source_id: 1,
    source_display_name: "ArcReel Market",
    type: "endpoint",
    slug: "alpha",
    path: "endpoints/alpha/definition.json",
    name: "Alpha Video",
    author: "ArcReel",
    version: "1.2.0",
    media_type: "video",
    description: "官方的 Alpha 视频接口。",
    homepage: null,
    icon: null,
    min_app_version: null,
    min_app_version_satisfied: true,
    installation: null,
    ...overrides,
  };
}

const ENTRIES: MarketEntry[] = [
  makeEntry(),
  makeEntry({ slug: "zeta", name: "Zeta Gateway", author: "Kaze Studio", description: "通用网关协议。" }),
  makeEntry({
    source_id: 2,
    source_display_name: "团队市场",
    name: "Alpha 团队版",
    author: "someone",
    version: "0.3.0",
    description: "经内网转发。",
  }),
];

const SOURCES = [OFFICIAL, TEAM, DISABLED];

const SYSTEM_CONFIG = {
  settings: { market_github_proxy_prefix: "https://old.example.com/" },
  options: {},
} as unknown as GetSystemConfigResponse;

function renderMarket(tab?: "shared" | "settings", extra = "") {
  const location = memoryLocation({
    path: `/app/settings?section=market${tab ? `&tab=${tab}` : ""}${extra}`,
    record: true,
  });
  render(
    <Router hook={location.hook} searchHook={location.searchHook}>
      <LeaveGuardProvider>
        <MarketSection />
      </LeaveGuardProvider>
    </Router>,
  );
  return location;
}


function sourceOrder(): string[] {
  return screen
    .getAllByRole("button", { name: /^调整「.+」的顺序$/ })
    .map((handle) => handle.getAttribute("aria-label")?.replace(/^调整「(.+)」的顺序$/, "$1") ?? "");
}

async function sourcesLoaded() {
  await screen.findByRole("button", { name: "调整「ArcReel Market」的顺序" });
}


async function chooseSourceAction(name: string, action: string) {
  await userEvent.click(screen.getByRole("button", { name: `「${name}」的更多操作` }));
  await userEvent.click(await screen.findByRole("menuitem", { name: action }));
}

async function renameSource(name: string, next: string) {
  await chooseSourceAction(name, "重命名");
  const dialog = await screen.findByRole("dialog", { name: "重命名市场源" });
  const input = within(dialog).getByRole("textbox", { name: "显示名称" });
  await userEvent.clear(input);
  await userEvent.type(input, `${next}{Enter}`);
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
}

const enableSwitch = (name: string) => screen.getByRole("switch", { name: `启用「${name}」` });

describe("MarketSection", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.restoreAllMocks();
    vi.spyOn(API, "listMarketSources").mockResolvedValue({ sources: SOURCES, official_service_available: false });
    vi.spyOn(API, "refreshMarketSources").mockResolvedValue({ sources: [], official_service_available: false });
    vi.spyOn(API, "listMarketEntries").mockResolvedValue({ entries: ENTRIES, app_version: "0.30.0" });
    vi.spyOn(API, "getMarketEntryIcon").mockRejectedValue(new Error("no icon"));
    vi.spyOn(API, "listMarketEntryAggregates").mockResolvedValue({ items: [] });
    vi.spyOn(API, "listMarketSubmissions").mockResolvedValue({ submissions: [] });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue(SYSTEM_CONFIG);
  });


  it("市场源删除成功后退场期间不能再次确认", async () => {
    const remove = vi.spyOn(API, "deleteMarketSource").mockResolvedValue(undefined);
    renderMarket("settings");
    await sourcesLoaded();
    await chooseSourceAction(TEAM.display_name, "删除");
    const dialog = await screen.findByRole("alertdialog");
    dialog.getAnimations = () => [];
    const confirm = within(dialog).getByRole("button", { name: "删除" });
    await act(async () => { fireEvent.click(confirm); });
    expect(dialog).toHaveAttribute("inert");
    expect(confirm).toBeDisabled();
    fireEvent.click(confirm);
    expect(remove).toHaveBeenCalledExactlyOnceWith(TEAM.id);
  });

  it("官方源连接失败时从浏览页直接定位到 GitHub 代理前缀", async () => {
    vi.mocked(API.listMarketSources).mockResolvedValue({
      official_service_available: false,
      sources: [
        makeSource({ status: "unreachable", last_error: "request failed: ConnectError", fetched_at: null }),
        TEAM,
      ],
    });
    const location = renderMarket();
    const jump = await screen.findByRole("button", { name: "设置 GitHub 代理" });
    expect(screen.getByText(/无法连接官方市场源/)).toBeVisible();
    expect(screen.getByText(/ArcReel Market.*ConnectError/)).toBeVisible();
    expect(screen.getByText(/团队市场.*HTTP 404/)).toBeVisible();
    await userEvent.click(jump);
    expect(location.history.at(-1)).toContain("tab=settings");
    expect(await screen.findByRole("textbox", { name: "代理前缀" })).toHaveFocus();
  });

  it("自定义源连接失败或官方源索引无效时保留原始提示", async () => {
    vi.mocked(API.listMarketSources).mockResolvedValue({
      official_service_available: false,
      sources: [
        makeSource({ status: "invalid_index", last_error: "invalid JSON" }),
        { ...TEAM, last_error: "request failed: ConnectError" },
      ],
    });
    renderMarket();
    expect(await screen.findByText(/团队市场.*ConnectError/)).toBeVisible();
    expect(screen.getByText(/ArcReel Market.*invalid JSON/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "设置 GitHub 代理" })).not.toBeInTheDocument();
  });

  it("官方服务启用时按安装量排序，评分排序将不足三票的条目置后", async () => {
    vi.mocked(API.listMarketSources).mockResolvedValue({ sources: SOURCES, official_service_available: true });
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    const entries = ["Alpha", "Bravo", "Charlie"].map((name) => makeEntry({ type: "skill", name, slug: name.toLowerCase() }));
    vi.mocked(API.listMarketEntries).mockResolvedValue({ entries, app_version: null });
    vi.mocked(API.listMarketEntryAggregates).mockResolvedValue({ items: entries.map(({ slug }, i) => ({
      source_id: 1, slug, installs: [10, 10, 90][i], rating_count: [3, 6, 2][i], rating_average: [3, 4, 5][i],
    })) });
    renderMarket();
    const order = () => screen.getAllByRole("article").map((card) => within(card).getByRole("heading").textContent);
    await waitFor(() => expect(order()).toEqual(["Charlie", "Bravo", "Alpha"]));
    expect(screen.queryByText("技能安装到")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("combobox"));
    await userEvent.click(await screen.findByRole("option", { name: "评分最高" }));
    expect(order()).toEqual(["Bravo", "Alpha", "Charlie"]);
    await userEvent.click(screen.getByRole("combobox"));
    await userEvent.click(await screen.findByRole("option", { name: "名称" }));
    expect(order()).toEqual(["Alpha", "Bravo", "Charlie"]);
  });

  it("项目安装的技能在全局市场回显并允许修改自己的评分", async () => {
    vi.mocked(API.listMarketSources).mockResolvedValue({ sources: SOURCES, official_service_available: true });
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    const entry = makeEntry({ type: "skill", installed_anywhere: true, installed_project: true });
    vi.mocked(API.listMarketEntries).mockResolvedValue({ entries: [entry], app_version: null });
    vi.mocked(API.listMarketEntryAggregates).mockResolvedValue({ items: [{
      source_id: 1, slug: entry.slug, installs: 1, rating_count: 1, rating_average: null, my_rating: 4,
    }] });
    vi.spyOn(API, "previewMarketSkill").mockResolvedValue({
      version: entry.version, digest: "checked", content: "Read me", has_scripts: false, files: [],
    });
    const rate = vi.spyOn(API, "rateMarketEntry").mockResolvedValue();
    renderMarket();
    expect(await screen.findByText("项目已装")).toBeVisible();
    await userEvent.click(screen.getByText(entry.name));
    const group = within(await screen.findByRole("radiogroup"));
    expect(group.getAllByRole("radio")[3]).toBeChecked();
    await userEvent.click(group.getAllByRole("radio")[1]);
    expect(rate).toHaveBeenCalledWith(1, entry.slug, 2, undefined);
  });

  it("关闭官方服务时按名称浏览，搜索可跳转到另一类匹配结果", async () => {
    const entries = ["Zulu", "Alpha"].map((name) => makeEntry({ name, slug: name.toLowerCase(), type: "skill" }));
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.mocked(API.listMarketEntries).mockResolvedValue({ entries: [...entries, ...ENTRIES], app_version: null });
    renderMarket();
    const cards = await screen.findAllByRole("article");
    expect(cards.map((card) => within(card).getByRole("heading").textContent)).toEqual(["Alpha", "Zulu"]);
    await userEvent.type(screen.getByRole("searchbox"), "Zeta");
    await userEvent.click(screen.getByRole("button", { name: "调用端点 中还有匹配结果" }));
    expect(screen.getByText("Zeta Gateway")).toBeVisible();
    await userEvent.click(screen.getByRole("tab", { name: "我的投稿" }));
    expect(await screen.findByText("分享到官方市场需要使用官方服务。")).toBeVisible();
    expect(API.listMarketEntryAggregates).not.toHaveBeenCalled();
    expect(API.listMarketSubmissions).not.toHaveBeenCalled();
  });

  it("我的投稿区分技能、端点和已删除端点的记录", async () => {
    vi.mocked(API.listMarketSources).mockResolvedValue({ sources: SOURCES, official_service_available: true });
    const common = { endpoint_id: null, endpoint_key: null, endpoint_display_name: null,
      status: "merged" as const, stale: false, slug: "writer", type: "endpoint" };
    vi.mocked(API.listMarketSubmissions).mockResolvedValue({ submissions: [
      { ...common, type: "skill", entry_type: "skill", scope: "global", title: "Writer", pr_url: "https://example.org/1" },
      { ...common, endpoint_id: 42, endpoint_key: "ce-42", endpoint_display_name: "Video", pr_url: "https://example.org/2" },
      { ...common, title: "Archived", pr_url: "https://example.org/3" },
    ] });
    renderMarket("shared");
    expect(await screen.findByRole("link", { name: "Writer" })).toHaveAttribute("href", "/app/settings?section=agent-skills");
    expect(screen.getByRole("link", { name: "Video" })).toHaveAttribute("href", "/app/settings?section=endpoints&endpoint=ce-42");
    expect(screen.getByRole("link", { name: "Archived" })).toHaveAttribute("href", "https://example.org/3");
  });

  it("已安装筛选不改变来源总数，项目安装也计入", async () => {
    const entries = [
      makeEntry({ type: "skill", slug: "dialogue", name: "Dialogue", title: "对白", installed_anywhere: true }),
      makeEntry({ type: "skill", slug: "music", name: "Music" }),
    ];
    vi.mocked(API.listMarketEntries).mockResolvedValue({ entries, app_version: null });
    renderMarket();
    expect(await screen.findByText("Music")).toBeVisible();
    const toggle = screen.getByRole("button", { name: "已安装" });
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("对白")).toBeVisible();
    expect(screen.queryByText("Music")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "创作技能" })).toHaveTextContent("· 2");
    await userEvent.click(toggle);
    expect(screen.getByText("Music")).toBeVisible();
  });

  it("端点深链直接显示调用端点", async () => {
    renderMarket(undefined, "&type=endpoint");
    expect(await screen.findByText("Alpha Video")).toBeVisible();
  });

  function renderSkillMarket() {
    const description = "技能简介".repeat(500);
    const skill = makeEntry({ type: "skill", slug: "dialogue", name: "Dialogue", media_type: "", description,
      icon_name: "mic", has_scripts: true, user_invocable: true });
    const catalog = { entries: [...ENTRIES, skill], app_version: "1.0.0" };
    const entries = vi.mocked(API.listMarketEntries).mockResolvedValue(catalog);
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [{
      name: "demo", title: "演示项目", style: "", thumbnail: null, status: {}, last_activity_at: null,
    }] });
    vi.spyOn(API, "previewMarketSkill").mockResolvedValue({
      version: skill.version, digest: "checked", content: "Use short sentences.", has_scripts: true,
      files: [{ path: "scripts/check.py", size: 12, sha256: "a".repeat(64), content: "print(123)" }],
    });
    const install = vi.spyOn(API, "installMarketSkill").mockResolvedValue({
      state: "current", installed_version: skill.version, modified: false,
    });
    renderMarket();
    return { description, catalog, entries, install };
  }

  it("筛选与预览技能，默认安装到全局", async () => {
    const { description, install } = renderSkillMarket();
    expect(await screen.findByText("Dialogue")).toBeVisible();
    const card = screen.getByRole("article", { name: "Dialogue" });
    expect(card.querySelector('[data-skill-icon="mic"]')).toBeInTheDocument();
    expect(within(card).getByText("/dialogue")).toBeVisible();
    expect(within(card).queryByText(/含脚本/)).not.toBeInTheDocument();
    const endpoints = screen.getByRole("button", { name: "调用端点" });
    expect(endpoints).toHaveTextContent("· 3");
    await userEvent.click(endpoints);
    expect(screen.queryByText("Dialogue")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "创作技能" }));
    expect(screen.queryByText("Alpha Video")).not.toBeInTheDocument();
    await userEvent.click(screen.getByText("Dialogue"));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("combobox")).toAppearBefore(dialog.getByText(description));
    expect(dialog.getByText(description).closest('[data-slot="dialog-body"]')).toBeInTheDocument();
    expect(await dialog.findByText("Use short sentences.")).toBeVisible();
    expect(dialog.getByRole("button", { name: "scripts/check.py" })).toBeVisible();
    expect(dialog.getByText(/含脚本/)).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "scripts/check.py" }));
    expect(dialog.getByText("print(123)")).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "确认安装" }));
    expect(install).toHaveBeenCalledWith(1, "dialogue", "checked", undefined, false);
  });

  it("项目加载失败时恢复全局，重试完成后才可安装到项目", async () => {
    const { catalog, entries, install } = renderSkillMarket();
    await userEvent.click(await screen.findByText("Dialogue"));
    const dialog = within(await screen.findByRole("dialog"));
    const confirm = dialog.getByRole("button", { name: "确认安装" });
    const selectProject = async () => {
      await userEvent.click(dialog.getByRole("combobox"));
      await userEvent.click(await screen.findByRole("option", { name: "演示项目" }));
    };
    entries.mockRejectedValueOnce(new Error("project unavailable"));
    await selectProject();
    await waitFor(() => expect(dialog.getByRole("combobox")).toHaveTextContent("全局"));
    const retry = createDeferred<typeof catalog>();
    entries.mockReturnValueOnce(retry.promise);
    await selectProject();
    expect(entries).toHaveBeenLastCalledWith(expect.objectContaining({ project: "demo" }));
    expect(confirm).toBeDisabled();
    await act(async () => retry.resolve(catalog));
    expect(confirm).toBeEnabled();
    await userEvent.click(confirm);
    expect(install).toHaveBeenCalledWith(1, "dialogue", "checked", "demo", false);
  });

  it("升级本地改过的技能前明确确认回收站备份", async () => {
    const skill = makeEntry({
      type: "skill", slug: "dialogue", name: "Dialogue", media_type: "",
      installation: { state: "update_available", installed_version: "1.0.0", modified: true },
    });
    vi.mocked(API.listMarketEntries).mockResolvedValue({ entries: [skill], app_version: "1.0.0" });
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "previewMarketSkill").mockResolvedValue({
      version: skill.version, digest: "checked", content: "New skill", has_scripts: false,
      files: [{ path: "SKILL.md", size: 12, sha256: "a".repeat(64), content: "print(123)" }],
    });
    const install = vi.spyOn(API, "installMarketSkill").mockResolvedValue({
      state: "current", installed_version: skill.version, modified: false,
    });
    renderMarket();
    expect(await screen.findByText("可更新")).toBeVisible();
    expect(screen.getByText("已本地修改")).toBeVisible();
    await userEvent.click(screen.getByText("更新"));
    await userEvent.click(await screen.findByText("更新到 v1.2.0"));
    expect(await screen.findByText(/回收站/)).toBeVisible();
    expect(install).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "确认" }));
    expect(install).toHaveBeenCalledWith(1, "dialogue", "checked", undefined, true);
  });

  it("shows proxy save actions only until the edit is discarded", async () => {
    renderMarket("settings");
    const prefix = await screen.findByRole("textbox", { name: "代理前缀" });
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    await userEvent.type(prefix, "proxy/");
    expect(screen.getByRole("button", { name: "保存" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(prefix).toHaveValue("https://old.example.com/");
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  });

  describe("market sources", () => {

    it("keeps concurrent rename and toggle results when their responses arrive out of order", async () => {
      const rename = createDeferred<MarketSourceInfo>();
      const toggle = createDeferred<MarketSourceInfo>();
      vi.spyOn(API, "updateMarketSource").mockImplementation((_id, patch) =>
        "display_name" in patch ? rename.promise : toggle.promise,
      );
      renderMarket("settings");
      await sourcesLoaded();

      await renameSource("团队市场", "同事的源");
      await userEvent.click(enableSwitch("同事的源"));

      await act(async () => toggle.resolve({ ...TEAM, is_enabled: false }));
      expect(enableSwitch("同事的源")).not.toBeChecked();
      await act(async () => rename.resolve({ ...TEAM, display_name: "同事的源", is_enabled: true }));
      expect(enableSwitch("同事的源")).not.toBeChecked();
      expect(sourceOrder()).toContain("同事的源");
    });

    it("sends repeated toggles of one source in order and keeps the last intent", async () => {
      const off = createDeferred<MarketSourceInfo>();
      const on = createDeferred<MarketSourceInfo>();
      const update = vi.spyOn(API, "updateMarketSource").mockReturnValueOnce(off.promise).mockReturnValueOnce(on.promise);
      renderMarket("settings");
      await sourcesLoaded();

      await userEvent.click(enableSwitch("团队市场"));
      await userEvent.click(enableSwitch("团队市场"));
      expect(update).toHaveBeenCalledTimes(1);
      expect(enableSwitch("团队市场")).toBeChecked();

      on.resolve({ ...TEAM, is_enabled: true });
      off.resolve({ ...TEAM, is_enabled: false });

      await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
      expect(update).toHaveBeenLastCalledWith(2, { is_enabled: true });
      await waitFor(() => expect(enableSwitch("团队市场")).toBeChecked());
    });

    it("restores the last confirmed value when every queued toggle fails", async () => {
      const off = createDeferred<MarketSourceInfo>();
      const on = createDeferred<MarketSourceInfo>();
      vi.spyOn(API, "updateMarketSource").mockReturnValueOnce(off.promise).mockReturnValueOnce(on.promise);
      renderMarket("settings");
      await sourcesLoaded();

      await userEvent.click(enableSwitch("团队市场"));
      await userEvent.click(enableSwitch("团队市场"));
      off.reject(new Error("offline"));
      await waitFor(() => expect(API.updateMarketSource).toHaveBeenCalledTimes(2));
      on.reject(new Error("offline"));

      await waitFor(() => expect(useAppStore.getState().toast?.text).toContain("offline"));
      expect(enableSwitch("团队市场")).toBeChecked();
    });

    it("rolls back only the failed field when a concurrent update fails", async () => {
      const rename = createDeferred<MarketSourceInfo>();
      const toggle = createDeferred<MarketSourceInfo>();
      vi.spyOn(API, "updateMarketSource").mockImplementation((_id, patch) =>
        "display_name" in patch ? rename.promise : toggle.promise,
      );
      renderMarket("settings");
      await sourcesLoaded();

      await renameSource("团队市场", "同事的源");
      await userEvent.click(enableSwitch("同事的源"));

      toggle.resolve({ ...TEAM, is_enabled: false });
      rename.reject(new Error("rename failed"));

      await waitFor(() => expect(sourceOrder()).toContain("团队市场"));
      expect(enableSwitch("团队市场")).not.toBeChecked();
    });

    it("keeps an enablement change made while saving a new order", async () => {
      const reorder = createDeferred<MarketSourceListResponse>();
      vi.spyOn(API, "reorderMarketSources").mockReturnValue(reorder.promise);
      vi.spyOn(API, "updateMarketSource").mockImplementation(async (id, patch) => ({ ...TEAM, id, ...patch }));
      renderMarket("settings");
      await sourcesLoaded();

      await chooseSourceAction("团队市场", "上移");
      await userEvent.click(enableSwitch("团队市场"));
      await waitFor(() => expect(enableSwitch("团队市场")).not.toBeChecked());

      reorder.resolve({ official_service_available: false, sources: [{ ...TEAM, position: 0 }, { ...OFFICIAL, position: 1 }, DISABLED] });

      await waitFor(() => expect(sourceOrder()).toEqual(["团队市场", "ArcReel Market", "停用的源"]));
      expect(enableSwitch("团队市场")).not.toBeChecked();
    });
  });
});
