import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { SystemSettingsLayout } from "@/components/studio/system-settings/SystemSettingsLayout";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import type { GetSystemConfigResponse, GetSystemVersionResponse, ProviderInfo } from "@/types";


function makeConfigResponse(
  overrides?: Partial<GetSystemConfigResponse["settings"]>,
): GetSystemConfigResponse {
  return {
    settings: {
      default_video_backend: "gemini/veo-3",
      default_image_backend: "gemini/imagen-4",
      video_generate_audio: true,
      video_poll_timeout_seconds: 3600,
      agent_configured: true,
      ...overrides,
    },
    options: {
      video_backends: ["gemini/veo-3"],
      image_backends: ["gemini/imagen-4"],
      text_backends: [],
    },
  };
}

function makeProviders(overrides?: Partial<ProviderInfo>): { providers: ProviderInfo[] } {
  return {
    providers: [
      {
        id: "gemini",
        display_name: "Google Gemini",
        description: "Google Gemini API",
        status: "ready",
        media_types: ["image", "video", "text"],
        capabilities: [],
        credential_count: 1,
        models: {},
        ...overrides,
      },
    ],
  };
}

function makeVersionResponse(overrides?: Partial<GetSystemVersionResponse>): GetSystemVersionResponse {
  return {
    current: { version: "0.9.0" },
    latest: {
      version: "0.9.1",
      tag_name: "v0.9.1",
      name: "0.9.1",
      body: "## What's Changed\n- add about tab",
      html_url: "https://github.com/example/ArcReel/releases/tag/v0.9.1",
      published_at: "2026-04-21T08:00:00Z",
    },
    has_update: true,
    checked_at: "2026-04-21T09:00:00Z",
    update_check_error: null,
    ...overrides,
  };
}

function renderPage(path = "/app/settings", searchPath?: string, onRender?: () => void) {
  const location = memoryLocation({ path, searchPath, record: true });
  render(
    <Router hook={location.hook}>
      <LeaveGuardProvider>
        {onRender ? <Profiler id="settings" onRender={onRender}><SystemSettingsLayout /></Profiler> : <SystemSettingsLayout />}
      </LeaveGuardProvider>
    </Router>,
  );
  return location;
}


describe("SystemSettingsLayout", () => {
  beforeEach(() => {
    useHarnessStatusStore.getState().reset();
    useConfigStatusStore.setState(useConfigStatusStore.getInitialState(), true);
    sessionStorage.clear();
    vi.restoreAllMocks();

    vi.spyOn(API, "checkAgentCliUpdates").mockResolvedValue({ engines: [] });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue(makeConfigResponse());
    vi.spyOn(API, "getProviders").mockResolvedValue(makeProviders());
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null });
    vi.spyOn(API, "getRecommendationChanges").mockResolvedValue({ changes: [] });
    vi.spyOn(API, "getSystemVersion").mockResolvedValue(makeVersionResponse());
    vi.spyOn(API, "getProviderConfig").mockResolvedValue({
      id: "gemini",
      display_name: "Google Gemini",
      status: "ready",
      media_types: ["image", "video"],
      capabilities: [],
      fields: [],
      supports_base_url: false,
    } as never);
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
  });

  it.each([true, false])("仅使用中的 Harness 在两级导航显示更新提示 (in_use=%s)", async (in_use) => {
    const status = { engines: [{
      engine_kind: "pi", display_name: "Pi", installed: true, version: "1.0", latest_version: "2.0",
      in_use, update_status: "update_available" as const, checked_at: new Date().toISOString(),
      resolved_path: null, real_path: null, resolved_source: "managed" as const, explicit_path: null, manual_install_hint: "",
    }] };
    vi.mocked(API.checkAgentCliUpdates).mockResolvedValue(status);
    vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue(status);
    renderPage("/app/settings", "section=agent-harness");
    expect(await screen.findByText("有新版本")).toBeVisible();
    expect(API.checkAgentCliUpdates).toHaveBeenCalledExactlyOnceWith({ force: false, signal: undefined });
    for (const name of [/^Agent/, /^Harness/]) {
      const link = within(screen.getByRole("link", { name }));
      const dot = link.queryByRole("img", { name: "可更新 1 项" });
      expect(dot?.classList.contains("bg-primary") ?? false).toBe(in_use);
    }
  });

  it("技能市场深链选中独立的 AI 导航项", async () => {
    vi.spyOn(API, "listMarketSources").mockResolvedValue({ sources: [], official_service_available: false });
    vi.spyOn(API, "refreshMarketSources").mockResolvedValue({ sources: [], official_service_available: false });
    vi.spyOn(API, "listMarketEntries").mockResolvedValue({ entries: [], app_version: null });
    renderPage("/app/settings", "section=market");
    expect(screen.getByRole("link", { name: "技能市场" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByRole("button", { name: "创作技能" })).toBeVisible();
  });

  it("旧外观链接打开通用页，在主题预览卡中切换主题", async () => {
    const user = userEvent.setup();
    renderPage("/app/settings", "section=appearance");
    expect(screen.getByRole("link", { name: "通用" })).toHaveAttribute("aria-current", "page");
    await user.click(screen.getByRole("radio", { name: /深色/ }));
    expect(document.documentElement).toHaveClass("dark");
    await user.click(screen.getByRole("radio", { name: /跟随系统/ }));
  });

  it("缺少多种能力时，提示分别链接到对应的供应商筛选", async () => {
    const config = makeConfigResponse({ default_image_backend: "", default_video_backend: "" });
    config.options = { image_backends: [], video_backends: [], text_backends: [] };
    vi.mocked(API.getSystemConfig).mockResolvedValue(config);
    vi.mocked(API.getProviders).mockResolvedValue({ providers: [] });
    renderPage("/app/settings", "section=providers");
    const notice = within(await screen.findByRole("note", { name: "配置不完整" }));
    for (const [label, cap] of [["视频", "video"], ["图片", "image"]]) {
      expect(notice.getByRole("link", { name: `未配置支持${label}生成的供应商` }))
        .toHaveAttribute("href", `/app/settings?section=providers&cap=${cap}`);
    }
  });

  it("按能力筛选厂商，进入详情后返回原筛选，并显示独立赞助入口", async () => {
    const user = userEvent.setup();
    const sponsor = {
      id: "modelgo", display_name: "ModelGo", icon_key: "modelgo", url: "https://example.org/key",
      base_url: "https://api.modelgo.ai", discovery_format: "openai" as const,
      tagline: "ModelGo API", benefit: "多模型平台。首充最高赠25$", order: 0,
    };
    vi.mocked(API.getProviders).mockResolvedValue({ ...makeProviders({ media_types: ["image", "video"] }), sponsors: [sponsor] });
    renderPage("/app/settings", "section=providers&cap=audio");
    const subtitle = await screen.findByText(sponsor.benefit);
    expect(subtitle).toHaveAttribute("title", subtitle.textContent);
    expect(await screen.findByRole("link", { name: /官网/ })).toHaveAttribute("href", sponsor.url);
    expect(screen.queryByText("Google Gemini")).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "文本" }));
    expect(screen.getByRole("link", { name: "文本" })).toHaveAttribute("aria-current", "page");
    await user.click(screen.getByRole("link", { name: "全部" }));
    expect(screen.getByRole("link", { name: /成为赞助商/ })).toHaveAttribute("href", "mailto:support@arc-reel.com");
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent).filter((text) =>
      /^(已启用|赞助商|可添加)/.test(text ?? ""))).toEqual([expect.stringMatching(/^已启用/), "赞助商", expect.stringMatching(/^可添加/)]);
    expect(screen.queryByText("赞助")).not.toBeInTheDocument();
    const search = screen.getByRole("searchbox");
    await user.type(search, "modelgo");
    expect(screen.queryByText("Google Gemini")).not.toBeInTheDocument();
    await user.clear(search);
    await user.click(screen.getByRole("link", { name: "视频" }));
    // 赞助商预设没有模型清单，能力筛选不隐藏它。
    expect(screen.getByRole("heading", { name: "赞助商" })).toBeVisible();
    await user.click(screen.getByRole("link", { name: /Google Gemini/ }));
    expect(await screen.findByRole("link", { name: "返回供应商" })).toHaveAttribute("href", "/app/settings?section=providers&cap=video");
    expect(screen.queryByRole("link", { name: "未配置支持文本生成的供应商" })).not.toBeInTheDocument();
  });

  it("赞助商卡片以预设新建自定义供应商，直接打开新建地址时等目录读完再预填", async () => {
    const user = userEvent.setup();
    const sponsor = {
      id: "modelgo", display_name: "ModelGo", icon_key: "modelgo", url: "https://example.org/key",
      base_url: "https://api.modelgo.ai", discovery_format: "openai" as const,
      tagline: "一个 API Key 调用多款 AI 模型", benefit: "新用户首充最高赠 25 美元", order: 0,
    };
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [] });
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    vi.mocked(API.getProviders).mockImplementation(async () => {
      await pending;
      return { providers: [], sponsors: [sponsor] };
    });
    renderPage("/app/settings", "section=providers&custom=new&sponsor=modelgo");
    expect(screen.queryByRole("textbox", { name: "名称" })).not.toBeInTheDocument();
    release();
    expect(await screen.findByRole("textbox", { name: "名称" })).toHaveValue("ModelGo");
    expect(screen.getByRole("textbox", { name: "接口地址" })).toHaveValue("https://api.modelgo.ai");
    const banner = within(screen.getByRole("region", { name: "赞助商" }));
    expect(banner.getByText(sponsor.benefit)).toBeVisible();
    expect(banner.getByRole("link", { name: /获取 API Key/ })).toHaveAttribute("href", sponsor.url);

    await user.clear(screen.getByRole("textbox", { name: "接口地址" }));
    await user.type(screen.getByRole("textbox", { name: "接口地址" }), "https://relay.example.com");
    expect(screen.queryByRole("region", { name: "赞助商" })).not.toBeInTheDocument();
  });

  it.each([
    ["section=general&focus=deleted-projects", "回收站", "已删除项目"],
    ["section=storage&focus=deleted-projects", "回收站", "已删除项目"],
    ["section=storage", "媒体存储", "媒体存储"],
    ["section=media-storage", "媒体存储", "媒体存储"],
  ])("存储链接 %s 只展示对应分区", async (search, tab, title) => {
    renderPage("/app/settings", search);
    expect(screen.getByRole("link", { name: "存储与回收站" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByRole("link", { name: tab })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("heading", { name: title })).toBeVisible();
    expect(screen.getAllByRole("heading", { name: /^(媒体存储|已删除项目|诊断包)$/ })).toHaveLength(1);
  });

  it.each(["section=diagnostics", "tab=diagnostics", "section=storage&focus=diagnostics", "section=about"])(
    "诊断链接 %s 在关于页提供导出", async (search) => {
      renderPage("/app/settings", search);
      expect(screen.getByRole("link", { name: "关于" })).toHaveAttribute("aria-current", "page");
      expect(await screen.findByRole("heading", { name: "诊断包" })).toBeVisible();
    },
  );

  it("旧工具与记忆链接选中 MCP 服务，可直接切到记忆", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "listMcpServers").mockResolvedValue({ servers: [], effective: [] });
    renderPage("/app/settings", "section=agent-tools-memory");
    expect(await screen.findByRole("link", { name: "MCP 服务" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByRole("combobox", { name: "服务生效范围" })).toHaveTextContent("整个实例（所有项目）");
    expect(await screen.findByText("暂未登记第三方 MCP 服务。")).toBeVisible();
    const memory = screen.getByRole("link", { name: "记忆" });
    await user.click(memory);
    expect(memory).toHaveAttribute("aria-current", "page");
    expect(screen.queryByText("服务生效范围")).not.toBeInTheDocument();
  });

  it("通过旧的令牌地址同时访问自动配置提示词与令牌管理", async () => {
    vi.spyOn(API, "listApiKeys").mockResolvedValue([]);
    renderPage("/app/settings", "section=access-tokens");
    expect(await screen.findByRole("link", { name: "外部接入" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByText(/agent-installation-guide.md/)).toBeVisible();
    expect(document.activeElement).toContainElement(screen.getByRole("heading", { name: "访问令牌", level: 3 }));
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "手动配置" }));
    const steps = within(screen.getByRole("list", { name: "接入步骤" }));
    expect(steps.getByRole("button", { name: "创建访问令牌" })).toBeVisible();
    expect(steps.queryByText(/skills|agent-installation-guide/i)).not.toBeInTheDocument();
    expect(API.listApiKeys).toHaveBeenCalledTimes(1);
  });

  it("手动接入沿用有效令牌状态，复制当前客户端的 MCP 配置", async () => {
    vi.spyOn(API, "listApiKeys").mockResolvedValue([{
      id: 1, name: "test", key_prefix: "arc-test", created_at: "2026-01-01", expires_at: null, last_used_at: null,
    }]);
    const user = userEvent.setup();
    renderPage("/app/settings", "section=external-agent");
    await user.click(await screen.findByRole("button", { name: "手动配置" }));
    expect(await screen.findByText("已有 1 个有效令牌")).toBeVisible();
    const url = `${window.location.origin}/mcp`;
    expect(screen.getByText(url)).toBeVisible();
    async function copyConfig() {
      await user.click(screen.getByRole("button", { name: "复制 MCP 配置" }));
      return navigator.clipboard.readText();
    }
    expect(await copyConfig()).toBe(`claude mcp add --transport http arcreel ${url} --header "Authorization: Bearer <YOUR_ARC_TOKEN>"`);
    await user.click(screen.getByRole("button", { name: "Codex" }));
    expect(screen.getByText(/export ARCREEL_API_KEY/)).toBeVisible();
    expect(await copyConfig()).toBe(`[mcp_servers.arcreel]\nurl = "${url}"\nbearer_token_env_var = "ARCREEL_API_KEY"`);
    const headers = { Authorization: "Bearer <YOUR_ARC_TOKEN>" };
    await user.click(screen.getByRole("button", { name: "Cursor" }));
    expect(JSON.parse(await copyConfig())).toEqual({ mcpServers: { arcreel: { url, headers } } });
    await user.click(screen.getByRole("button", { name: "通用 JSON" }));
    expect(JSON.parse(await copyConfig())).toEqual({ mcpServers: { arcreel: { type: "http", url, headers } } });
  });

  it("厂商列表刚出现时切到默认模型，默认选中的厂商不会把用户带回详情", async () => {
    // 在列表首次提交时点击，稳定复现目录响应和用户导航落在同一帧的情况。
    let clicked = false;
    const { history } = renderPage("/app/settings", "section=providers", () => {
      if (clicked || !screen.queryByRole("searchbox", { name: "搜索厂商或方案" })) return;
      clicked = true;
      screen.getByRole("link", { name: "默认模型" }).click();
    });
    await waitFor(() => expect(history).toEqual(["/app/settings?section=default-models"]));
    await screen.findByRole("heading", { name: "默认模型", level: 2 });
  });

  it("切换设置分区前拦截未保存的修改，放弃修改后才切换", async () => {
    const user = userEvent.setup();
    renderPage("/app/settings", "section=default-models");
    const models = screen.getByRole("link", { name: "默认模型" });
    const usage = screen.getByRole("link", { name: "用量与费用" });

    const timeout = await screen.findByRole("textbox", { name: "视频轮询超时（秒）" });
    await user.clear(timeout);
    await user.type(timeout, "7200");
    await user.click(usage);

    const dialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    expect(models).toHaveAttribute("aria-current", "page");

    await user.click(within(dialog).getByRole("button", { name: "放弃修改" }));
    await waitFor(() => expect(usage).toHaveAttribute("aria-current", "page"));
  });

  it.each([
    ["demo", "demo", "回到《掌声寄存处》", "/app/studio/demo/episodes/1/shots?shot=E1S02"],
    ["demo", "other", "回到《掌声寄存处》", "/app/studio"],
    ["other", "other", "回到大厅", "/app/studio"],
  ])("返回按钮写明来源；来源项目已不在时回到同一外壳的大厅（进入时 %s，返回时 %s）", async (initial, listed, label, expected) => {
    sessionStorage.setItem("arcreel:returnTo", "/app/studio/demo/episodes/1/shots?shot=E1S02");
    vi.spyOn(API, "listProjects")
      .mockResolvedValueOnce({ projects: [{ name: initial, title: "掌声寄存处" }] } as never)
      .mockResolvedValue({ projects: [{ name: listed, title: "掌声寄存处" }] } as never);
    const user = userEvent.setup();
    const { history } = renderPage("/app/settings", "section=about");

    await user.click(await screen.findByRole("button", { name: label }));

    expect(history.at(-1)).toBe(expected);
  });
});
