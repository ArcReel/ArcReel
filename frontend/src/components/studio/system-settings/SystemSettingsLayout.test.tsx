import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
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
      default_text_backend: "gemini/gemini-3-flash",
      text_backend_simple: "",
      text_backend_complex: "",
      video_generate_audio: true,
      video_poll_timeout_seconds: 3600,
      agent_configured: true,
      agent_session_cleanup_delay_seconds: 300,
      agent_max_concurrent_sessions: 5,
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
    useConfigStatusStore.setState(useConfigStatusStore.getInitialState(), true);
    sessionStorage.clear();
    vi.restoreAllMocks();

    vi.spyOn(API, "getSystemConfig").mockResolvedValue(makeConfigResponse());
    vi.spyOn(API, "getProviders").mockResolvedValue(makeProviders());
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null, text: null });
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

  it("从外观页更改动效时立即更新有效状态，不影响透明度", async () => {
    const user = userEvent.setup();
    renderPage("/app/settings", "section=appearance");
    const motion = screen.getByRole("group", { name: "减弱动态" });
    const transparency = screen.getByRole("group", { name: "减少透明度" });
    await user.click(within(motion).getByRole("button", { name: "始终开启" }));
    expect(screen.getByText("当前已开启")).toBeVisible();
    await user.click(within(motion).getByRole("button", { name: "始终关闭" }));
    expect(screen.queryByText("当前已开启")).not.toBeInTheDocument();
    expect(within(transparency).getByRole("button", { name: "跟随系统" })).toHaveAttribute("aria-pressed", "true");
    await user.click(within(motion).getByRole("button", { name: "跟随系统" }));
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
