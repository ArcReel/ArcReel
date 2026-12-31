import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { API, ApiRequestError } from "@/api";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type { ProviderModelItem } from "@/types";
import { AddModelDialog } from "./AddModelDialog";

const MOCK_MODEL: ProviderModelItem = {
  model_id: "qwen-audio-3.1-tts-next",
  api_model_name: "qwen-audio-3.1-tts-next",
  display_name: "qwen-audio-3.1-tts-next",
  media_type: "audio",
  enabled: true,
  is_default: true,
  official: false,
  flags: [],
  price: null,
  lifecycle: { status: "available", shutdown_date: null, successor: null },
  endpoint: "openai-tts",
  min_app_version: null,
  min_app_version_satisfied: true,
};

describe("AddModelDialog", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useEndpointCatalogStore.setState({
      initialized: true,
      loading: false,
      endpoints: [
        {
          key: "openai-tts",
          media_type: "audio",
          family: "openai",
          kind: "python",
          source: "builtin",
          display_name_key: "endpoint_openai_tts_display",
          display_name: null,
          request_method: "POST",
          request_path_template: "/v1/audio/speech",
          image_capabilities: null,
          end_image_capable: false,
          image_url_input_supported: false,
          size_fixed: false,
          duration_fixed: false,
          duration_frame_rate_missing: false,
          duration_tier_empty: false,
          native_resolution: null,
          requests: [],
        },
      ],
    });
  });

  it("opens inline endpoint picker when endpoint_required is returned and submits with chosen endpoint", async () => {
    const addSpy = vi
      .spyOn(API, "addProviderModel")
      .mockRejectedValueOnce(new ApiRequestError("未能自动识别该模型的调用端点，请手动选择", undefined, 422, undefined, "endpoint_required"))
      .mockResolvedValueOnce({ model: MOCK_MODEL, official: false });
    const onAdded = vi.fn();

    render(
      <AddModelDialog
        open
        onOpenChange={vi.fn()}
        providerId="custom-1"
        providerName="Verify Relay"
        builtin={false}
        protocol="openai"
        models={[]}
        onAdded={onAdded}
      />,
    );

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "qwen-audio-3.1-tts-next" } });
    fireEvent.click(screen.getByText(/添加「qwen-audio-3\.1-tts-next」/));

    await waitFor(() => {
      expect(screen.getByText("选择调用端点")).toBeInTheDocument();
    });
    expect(screen.getByText("qwen-audio-3.1-tts-next")).toBeInTheDocument();

    const confirmBtn = screen.getByRole("button", { name: "确认添加" });
    expect(confirmBtn).toBeDisabled();

    // Open EndpointSelect and pick OpenAI TTS
    fireEvent.click(screen.getByRole("combobox", { name: "调用端点" }));
    fireEvent.click(await screen.findByText("OpenAI 语音合成 (TTS)"));

    expect(confirmBtn).toBeEnabled();
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(addSpy).toHaveBeenLastCalledWith("custom-1", {
        model_id: "qwen-audio-3.1-tts-next",
        endpoint: "openai-tts",
      });
    });
    expect(onAdded).toHaveBeenCalledWith(MOCK_MODEL);
  });

  it("preserves backend-inferred media_type for builtin endpoint_required instead of defaulting to text", async () => {
    const addSpy = vi
      .spyOn(API, "addProviderModel")
      .mockRejectedValueOnce(
        new ApiRequestError(
          "未能自动识别该模型的调用端点，请手动选择",
          undefined,
          422,
          { code: "endpoint_required", media_type: "audio" },
          "endpoint_required",
        ),
      )
      .mockResolvedValueOnce({ model: { ...MOCK_MODEL, endpoint: "dashscope-tts" }, official: false });
    const onAdded = vi.fn();

    render(
      <AddModelDialog
        open
        onOpenChange={vi.fn()}
        providerId="dashscope"
        providerName="百炼"
        builtin
        builtinEndpointOptions={{
          text: [{ key: "dashscope-chat", display_name_key: "endpoint_dashscope_chat_display", display_name: null, image_url_input_supported: false }],
          audio: [{ key: "dashscope-tts", display_name_key: "endpoint_dashscope_tts_display", display_name: null, image_url_input_supported: false }],
        }}
        models={[]}
        onAdded={onAdded}
      />,
    );

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "qwen-audio-3.1-tts-next" } });
    fireEvent.click(screen.getByText(/添加「qwen-audio-3\.1-tts-next」/));

    await waitFor(() => {
      expect(screen.getByText("选择调用端点")).toBeInTheDocument();
    });

    const confirmBtn = screen.getByRole("button", { name: "确认添加" });
    expect(confirmBtn).toBeEnabled();
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(addSpy).toHaveBeenLastCalledWith("dashscope", {
        model_id: "qwen-audio-3.1-tts-next",
        media_type: "audio",
        endpoint: "dashscope-tts",
      });
    });
    expect(onAdded).toHaveBeenCalled();
  });
});
