import { systemApi } from "@/api/system";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { CHAT_ENDPOINT } from "@/test/endpoints";
import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type {
  EndpointDescriptor,
  SponsorPreset,
} from "@/types";
import { ProviderSection } from "./ProviderSection";
import { model, provider } from "./customProviderFormFixtures";
import { CustomProviderForm } from "./CustomProviderForm";

const IMAGE_ENDPOINT: EndpointDescriptor = {
  ...CHAT_ENDPOINT,
  key: "openai-images",
  media_type: "image",
  display_name: "图片生成",
  request_path_template: "/v1/images/generations",
  image_capabilities: ["text_to_image"],
};

const sponsor: SponsorPreset = {
  id: "modelgo", display_name: "ModelGo", icon_key: "modelgo", url: "https://example.org/key",
  base_url: "https://api.modelgo.ai", discovery_format: "openai", tagline: "一个 API Key 调用多款 AI 模型",
  benefit: "新用户首充最高赠 25 美元", order: 0,
};

const SETTINGS_PATH = "/app/settings?section=providers&custom=3";

function renderForm(props: Partial<Parameters<typeof CustomProviderForm>[0]> = {}) {
  const location = memoryLocation({ path: SETTINGS_PATH, record: true });
  const onSaved = props.onSaved ?? vi.fn();
  render(
    <Router hook={location.hook} searchHook={location.searchHook}>
      <LeaveGuardProvider>
        <CustomProviderForm {...props} onSaved={onSaved} />
      </LeaveGuardProvider>
    </Router>,
  );
  return { onSaved, location };
}

function fillRequiredFields() {
  fireEvent.change(screen.getByLabelText("名称"), { target: { value: "我的中转站" } });
  fireEvent.change(screen.getByLabelText("接口地址"), { target: { value: "https://api.example.invalid" } });
  fireEvent.change(screen.getByLabelText("密钥"), { target: { value: "sk-live" } });
  fireEvent.click(screen.getByRole("button", { name: "手动添加模型" }));
  fireEvent.change(screen.getByRole("textbox", { name: "模型 ID" }), { target: { value: "gpt-4o" } });
}

describe("CustomProviderForm", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [CHAT_ENDPOINT, IMAGE_ENDPOINT] });
    vi.spyOn(API, "createCustomProvider").mockRejectedValue(new Error("unexpected create"));
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [], discoverable: false });
  });

  it("retains the new provider draft through catalog failure and retry", async () => {
    const initial = createDeferred<{ providers: [] }>();
    vi.spyOn(API, "getProviders").mockReturnValueOnce(initial.promise).mockResolvedValue({ providers: [] });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue(undefined);
    const location = memoryLocation({ path: "/app/settings?section=providers&custom=new" });
    render(<Router hook={location.hook} searchHook={location.searchHook}><ProviderSection /></Router>);
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "Draft" } });
    await act(async () => initial.reject(new Error("offline")));
    expect(screen.getByRole("alert")).toHaveTextContent("offline");
    expect(screen.getByLabelText("名称")).toHaveValue("Draft");
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.getByLabelText("名称")).toHaveValue("Draft");
  });

  it.each([false, true])("keeps the sponsor draft on retry and fills a pristine form (edited=%s)", async (edited) => {
    vi.spyOn(API, "getProviders").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ providers: [], sponsors: [sponsor] });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue(undefined);
    const location = memoryLocation({ path: "/app/settings?section=providers&custom=new&sponsor=modelgo" });
    render(<Router hook={location.hook} searchHook={location.searchHook}><ProviderSection /></Router>);
    expect(await screen.findByRole("alert")).toHaveTextContent("offline");
    if (edited) fireEvent.change(screen.getByLabelText("名称"), { target: { value: "Draft" } });
    await userEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(screen.getByLabelText("名称")).toHaveValue(edited ? "Draft" : sponsor.display_name);
  });

  it("opens the endpoint market from a text model without a media filter", async () => {
    renderForm();
    await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));
    fillRequiredFields();
    fireEvent.click(screen.getByRole("button", { name: "高级 · 模型目录、绑定与端点" }));
    expect(screen.getByRole("link", { name: "没有合适的端点？从市场获取" }))
      .toHaveAttribute("href", "/app/settings?section=market&type=endpoint");
  });

  it("trims discovered IDs before matching existing draft names and adding new rows", async () => {
    vi.spyOn(API, "discoverModels").mockResolvedValue({
      not_applicable: false, reason: null,
      models: [model(1, " gpt-4o "), model(2, " new-model ")],
    });
    renderForm();
    fillRequiredFields();
    fireEvent.click(screen.getByRole("button", { name: "同步模型" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "同步模型" }));
    expect(await dialog.findByText("新增 1 · 更新 1 · 移除 0")).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "关闭" }));
    expect(screen.getByText("new-model")).toHaveTextContent(/^new-model$/, { normalizeWhitespace: false });
  });

  it("prefills a sponsor preset and keeps discovered path overrides for the endpoint each model saves with", async () => {
    const user = userEvent.setup();
    const seedreamPaths = { generate: "/v1/images/generations" };
    const seedream: EndpointDescriptor = {
      ...IMAGE_ENDPOINT,
      key: "ark-seedream-4",
      display_name: "Seedream",
      requests: [{ name: "generate", display_name_key: "cp_request_generate", default_path: "/images/generations", placeholders: ["model"], base_url_rule: "ensure_api_v3" }],
    };
    vi.mocked(API.listEndpointCatalog).mockResolvedValue({ endpoints: [CHAT_ENDPOINT, IMAGE_ENDPOINT, seedream] });
    vi.spyOn(API, "discoverModels").mockResolvedValue({
      not_applicable: false, reason: null,
      models: [{
        ...model(1, "doubao-seedream-5.0-flash", "ark-seedream-4"),
        is_default: true,
        path_overrides: seedreamPaths,
        path_overrides_by_endpoint: { "ark-seedream-4": seedreamPaths },
      }],
    });
    renderForm({ sponsor, sponsors: [sponsor] });
    await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));
    expect(screen.getByLabelText("名称")).toHaveValue("ModelGo");
    expect(screen.getByLabelText("接口地址")).toHaveValue("https://api.modelgo.ai");
    expect(within(screen.getByRole("region", { name: "赞助商" })).getByRole("link", { name: /获取 API Key/ }))
      .toHaveAttribute("href", sponsor.url);
    const report = vi.spyOn(systemApi, "recordExternalLink").mockResolvedValue();
    fireEvent.click(screen.getByRole("link", { name: /获取 API Key/ }));
    expect(report).toHaveBeenCalledWith({ category: "provider_key", target_host: "example.org", surface: "settings" });
    fireEvent.change(screen.getByLabelText("密钥"), { target: { value: "sk-live" } });
    fireEvent.click(screen.getByRole("button", { name: "同步模型" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "同步模型" }));
    expect(await dialog.findByText("新增 1 · 更新 0 · 移除 0")).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "关闭" }));

    const savedPaths = async () => {
      vi.mocked(API.createCustomProvider).mockClear();
      fireEvent.click(screen.getByRole("button", { name: "保存" }));
      await screen.findByRole("alert");
      const [request] = vi.mocked(API.createCustomProvider).mock.calls[0];
      expect(request).toMatchObject({ setup_method: "preset", display_name: "ModelGo", base_url: "https://api.modelgo.ai", discovery_format: "openai" });
      return request.models.map((m) => [m.endpoint, m.path_overrides]);
    };
    expect(await savedPaths()).toEqual([["ark-seedream-4", seedreamPaths]]);
    await user.click(screen.getByRole("button", { name: /编辑 doubao-seedream-5.0-flash/ }));
    await user.click(screen.getByRole("combobox", { name: "调用端点" }));
    await user.click(await screen.findByRole("option", { name: /图片生成/ }));
    expect(await savedPaths()).toEqual([["openai-images", null]]);
    await user.click(screen.getByRole("combobox", { name: "调用端点" }));
    await user.click(await screen.findByRole("option", { name: /Seedream/ }));
    expect(await savedPaths()).toEqual([["ark-seedream-4", seedreamPaths]]);
  });

  it("identifies creation from an endpoint configuration as import", async () => {
    renderForm({ initialEndpoint: CHAT_ENDPOINT.key });
    await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "Example" } });
    fireEvent.change(screen.getByLabelText("接口地址"), { target: { value: "https://api.example.invalid" } });
    fireEvent.change(screen.getByLabelText("密钥"), { target: { value: "key" } });
    fireEvent.change(screen.getByRole("textbox", { name: "模型 ID" }), { target: { value: "gpt-4o" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(API.createCustomProvider).toHaveBeenCalledWith(expect.objectContaining({ setup_method: "import" })));
  });

  it("blocks the save and names the missing field in the save bar when the provider name is empty", async () => {
    const { onSaved } = renderForm();
    fillRequiredFields();
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "" } });

    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("请填写供应商名称");
    expect(API.createCustomProvider).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("blocks the save when no model is enabled", async () => {
    renderForm();
    fillRequiredFields();
    fireEvent.click(screen.getByRole("checkbox", { name: "启用 gpt-4o" }));

    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("至少启用一个模型");
    expect(API.createCustomProvider).not.toHaveBeenCalled();
  });

  it("keeps the edits and shows the failure in the save bar when the save fails", async () => {
    vi.mocked(API.createCustomProvider).mockRejectedValue(new Error("网关拒绝"));
    const { onSaved } = renderForm();

    fillRequiredFields();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("网关拒绝");
    expect(onSaved).not.toHaveBeenCalled();
    expect(API.createCustomProvider).toHaveBeenCalledWith(expect.objectContaining({ setup_method: "manual" }));
    expect(screen.getByRole("textbox", { name: "模型 ID" })).toHaveValue("gpt-4o");
  });

  it("saves an existing provider without its models, so toggles made in the model list are kept", async () => {
    vi.spyOn(API, "fullUpdateCustomProvider").mockResolvedValue(provider([model(1, "gpt-4o")]));
    renderForm({ existing: provider([model(1, "gpt-4o")]) });
    await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));

    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "改过的名字" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(API.fullUpdateCustomProvider).toHaveBeenCalled());
    const payload = vi.mocked(API.fullUpdateCustomProvider).mock.calls[0][1];
    expect(payload.display_name).toBe("改过的名字");
    expect(payload).not.toHaveProperty("models");
  });

  it("protects stored key when base URL is changed and discards stale in-flight auto-verify response on edit", async () => {
    const pending = createDeferred<{
      success: boolean;
      operation: "list_models";
      latency_ms: number;
      error_code: null;
      message: string;
    }>();
    const byIdSpy = vi.spyOn(API, "checkCustomConnectivityById").mockReturnValue(pending.promise);
    const draftSpy = vi.spyOn(API, "checkCustomConnectivity").mockResolvedValue({
      success: true,
      operation: "list_models",
      latency_ms: 35,
      error_code: null,
      message: "连通正常",
    });

    renderForm({ existing: provider([model(1, "gpt-4o")]), autoVerify: true });
    await waitFor(() => expect(byIdSpy).toHaveBeenCalledWith(3, { signal: expect.any(AbortSignal) }));
    expect(screen.getByText("自动验证中…")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("接口地址"), { target: { value: "https://changed.example.invalid" } });
    await act(async () => {
      pending.resolve({
        success: true,
        operation: "list_models",
        latency_ms: 99,
        error_code: null,
        message: "过期自动验证结果",
      });
    });
    expect(screen.queryByText("过期自动验证结果")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "测试连接" }));
    expect(draftSpy).not.toHaveBeenCalled();
    expect(useAppStore.getState().toast?.text).toContain("接口地址已修改");

    fireEvent.change(screen.getByLabelText("密钥"), { target: { value: "sk-new" } });
    fireEvent.click(screen.getByRole("button", { name: "测试连接" }));
    await waitFor(() => expect(draftSpy).toHaveBeenCalledTimes(1));
  });
});
