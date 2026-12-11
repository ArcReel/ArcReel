import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type { EndpointDescriptor } from "@/types";
import { CustomProviderForm } from "./CustomProviderForm";


const CHAT_ENDPOINT: EndpointDescriptor = {
  key: "openai-chat",
  media_type: "text",
  family: "openai",
  kind: "python",
  source: "builtin",
  display_name_key: "endpoint_openai_chat_display",
  display_name: null,
  request_method: "POST",
  request_path_template: "/v1/chat/completions",
  image_capabilities: null,
  end_image_capable: false,
  size_fixed: false,
  duration_fixed: false,
  duration_frame_rate_missing: false,
  duration_tier_empty: false,
  native_resolution: null,
  requests: [],
};

const DECLARATIVE_VIDEO_ENDPOINT: EndpointDescriptor = {
  key: "ce-1",
  media_type: "video",
  family: "custom",
  kind: "declarative",
  source: "custom",
  display_name_key: "",
  display_name: "我的声明式端点",
  request_method: "POST",
  request_path_template: "/v1/video/create",
  image_capabilities: null,
  end_image_capable: true,
  size_fixed: false,
  duration_fixed: false,
  duration_frame_rate_missing: false,
  duration_tier_empty: false,
  native_resolution: null,
  requests: [],
};

const COMFYUI_VIDEO_ENDPOINT: EndpointDescriptor = {
  key: "ce-2",
  media_type: "video",
  family: "custom",
  kind: "comfyui",
  source: "custom",
  display_name_key: "",
  display_name: "我的 Wan workflow",
  request_method: "POST",
  request_path_template: "/prompt",
  image_capabilities: null,
  end_image_capable: false,
  size_fixed: false,
  duration_fixed: false,
  duration_frame_rate_missing: false,
  duration_tier_empty: false,
  native_resolution: null,
  requests: [],
};

const ALL_ENDPOINTS = [CHAT_ENDPOINT, DECLARATIVE_VIDEO_ENDPOINT, COMFYUI_VIDEO_ENDPOINT];

const CREATED = {
  id: 9,
  display_name: "我的 ComfyUI",
  discovery_format: "comfyui" as const,
  base_url: "http://comfy.invalid:8188",
  api_key_masked: "••••",
  models: [],
  created_at: "2026-01-01T00:00:00Z",
  image_max_workers: null,
  video_max_workers: null,
  audio_max_workers: null,
};

function renderForm(initialEndpoint?: string) {
  render(<CustomProviderForm onSaved={vi.fn()} initialEndpoint={initialEndpoint} />);
}

const PROTOCOL_LABELS: Record<string, string> = { openai: "OpenAI 兼容", google: "Google AI Studio", comfyui: "ComfyUI" };

function protocolPicker() {
  return screen.getByRole("combobox", { name: "模型发现协议" });
}

async function selectProtocol(format: string) {
  const user = userEvent.setup();
  await user.click(protocolPicker());
  await user.click(await screen.findByRole("option", { name: PROTOCOL_LABELS[format] }));
}

function endpointPicker() {
  return screen.getByRole("combobox", { name: "调用端点" });
}


async function saveError() {
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  return await screen.findByRole("alert");
}

describe("CustomProviderForm（comfyui 协议）", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: ALL_ENDPOINTS });
    vi.spyOn(API, "createCustomProvider").mockRejectedValue(new Error("unexpected create"));
  });

  it("parks rows with nowhere to hang and holds back the save", async () => {
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({
      endpoints: [CHAT_ENDPOINT, DECLARATIVE_VIDEO_ENDPOINT],
    });
    renderForm();
    await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "手动添加模型" }));

    await selectProtocol("comfyui");

    expect(endpointPicker()).toHaveTextContent("未选择端点");
    expect(screen.getByText(/有模型行还没选 ComfyUI 端点/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "我的 ComfyUI" } });
    fireEvent.change(screen.getByLabelText("接口地址"), { target: { value: "http://comfy.invalid:8188" } });
    fireEvent.change(screen.getByRole("textbox", { name: "模型 ID" }), { target: { value: "wan-t2v" } });
    expect(await saveError()).toHaveTextContent("有模型行还没选 ComfyUI 端点");
    expect(API.createCustomProvider).not.toHaveBeenCalled();
  });

  it("writes a provider multiplier of 1 on create, since a ComfyUI provider defaults to 0", async () => {
    vi.mocked(API.createCustomProvider).mockResolvedValue(CREATED);
    vi.spyOn(API, "setProviderMultiplier").mockResolvedValue({ multiplier: 1, default: 0 });
    renderForm();
    await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));
    await selectProtocol("comfyui");
    fireEvent.click(screen.getByRole("button", { name: "手动添加模型" }));
    fireEvent.change(screen.getByLabelText("名称"), { target: { value: "我的 ComfyUI" } });
    fireEvent.change(screen.getByLabelText("接口地址"), { target: { value: "http://comfy.invalid:8188" } });
    fireEvent.change(screen.getByRole("textbox", { name: "模型 ID" }), { target: { value: "wan-t2v" } });
    const multiplierInput = screen.getByRole("textbox", { name: "供应商倍率" });
    expect(multiplierInput).toHaveAttribute("placeholder", "默认 0");
    fireEvent.change(multiplierInput, { target: { value: "1" } });

    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(API.setProviderMultiplier).toHaveBeenCalledWith("custom-9", 1));
  });
});
