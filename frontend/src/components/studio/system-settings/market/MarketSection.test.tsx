import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import "@/i18n";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { GetSystemConfigResponse, MarketEntry, MarketSourceInfo, OfficialServiceState } from "@/types";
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

const OFFICIAL_SERVICE_OFF: OfficialServiceState = {
  available: true,
  enabled: false,
  notice_seen: true,
  instance_id: null,
};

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
    vi.spyOn(API, "listMarketSources").mockResolvedValue({ sources: [OFFICIAL, TEAM, DISABLED] });
    vi.spyOn(API, "refreshMarketSources").mockResolvedValue({ sources: [] });
    vi.spyOn(API, "listMarketEntries").mockResolvedValue({ entries: ENTRIES, app_version: "0.30.0" });
    vi.spyOn(API, "getMarketEntryIcon").mockRejectedValue(new Error("no icon"));
    vi.spyOn(API, "getOfficialService").mockResolvedValue(OFFICIAL_SERVICE_OFF);
    vi.spyOn(API, "listMarketEntryAggregates").mockResolvedValue({ items: [] });
    vi.spyOn(API, "listMarketSubmissions").mockResolvedValue({ submissions: [] });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue(SYSTEM_CONFIG);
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

      toggle.resolve({ ...TEAM, is_enabled: false });
      rename.resolve({ ...TEAM, display_name: "同事的源", is_enabled: true });

      await waitFor(() => expect(enableSwitch("同事的源")).not.toBeChecked());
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
      const reorder = createDeferred<{ sources: MarketSourceInfo[] }>();
      vi.spyOn(API, "reorderMarketSources").mockReturnValue(reorder.promise);
      vi.spyOn(API, "updateMarketSource").mockImplementation(async (id, patch) => ({ ...TEAM, id, ...patch }));
      renderMarket("settings");
      await sourcesLoaded();

      await chooseSourceAction("团队市场", "上移");
      await userEvent.click(enableSwitch("团队市场"));
      await waitFor(() => expect(enableSwitch("团队市场")).not.toBeChecked());

      reorder.resolve({ sources: [{ ...TEAM, position: 0 }, { ...OFFICIAL, position: 1 }, DISABLED] });

      await waitFor(() => expect(sourceOrder()).toEqual(["团队市场", "ArcReel Market", "停用的源"]));
      expect(enableSwitch("团队市场")).not.toBeChecked();
    });
  });
});
