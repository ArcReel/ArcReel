import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { createDeferred } from "@/test/deferred";
import type { PresetProvider, ProtocolRoute } from "@/types/agent-connection";

import { AddCredentialModal } from "./AddCredentialModal";

beforeEach(() => {
  vi.spyOn(API, "listAgentProtocols").mockResolvedValue({
    protocols: [{
      protocol: "anthropic", supported_engine_kinds: ["claude_code"], available_engine_kinds: ["claude_code"],
      default_engine_kind: "claude_code", supports_presets: true,
    }],
  });
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
});

const presets: PresetProvider[] = [
  {
    id: "deepseek",
    display_name: "DeepSeek",
    icon_key: "DeepSeek",
    messages_url: "https://api.deepseek.com/anthropic",
    discovery_url: "https://api.deepseek.com",
    default_model: "deepseek-chat",
    suggested_models: ["deepseek-chat"],
    docs_url: null,
    api_key_url: "https://platform.deepseek.com/api_keys",
    notes: null,
    api_key_pattern: null,
    is_recommended: true,
  },
];

const presetsWithSecond: PresetProvider[] = [
  ...presets,
  {
    id: "moonshot",
    display_name: "Moonshot",
    icon_key: "Moonshot",
    messages_url: "https://api.moonshot.cn/anthropic",
    discovery_url: "https://api.moonshot.cn",
    default_model: "moonshot-v1",
    suggested_models: ["moonshot-v1"],
    docs_url: null,
    api_key_url: "https://platform.moonshot.cn/api_keys",
    notes: null,
    api_key_pattern: null,
    is_recommended: false,
  },
];

describe("AddCredentialModal", () => {
  it("offers protocols only when a compatible driver is available", async () => {
    const route = (protocol: ProtocolRoute["protocol"], engine: string, available: boolean): ProtocolRoute => ({
      protocol, default_engine_kind: engine, supported_engine_kinds: [engine],
      available_engine_kinds: available ? [engine] : [], supports_presets: protocol === "anthropic",
    });
    vi.mocked(API.listAgentProtocols).mockResolvedValue({
      protocols: [
        route("anthropic", "claude_code", true), route("openai_chat", "pi", true),
        route("openai_responses", "codex", false), route("gemini", "pi", false),
      ],
    });
    render(<AddCredentialModal open presets={presets} customSentinelId="__custom__" onSubmit={vi.fn()} onClose={vi.fn()} />);
    expect(await screen.findByTestId("protocol-chip-openai_chat")).toBeEnabled();
    expect(screen.getByTestId("protocol-chip-anthropic")).toBeEnabled();
    expect(screen.queryByTestId("protocol-chip-openai_responses")).not.toBeInTheDocument();
    expect(screen.queryByTestId("protocol-chip-gemini")).not.toBeInTheDocument();
  });

  it("allows subscription billing with a hidden invalid multiplier", async () => {
    const submit = vi.fn();
    render(<AddCredentialModal open presets={presets} customSentinelId="__custom__" onSubmit={submit} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/ }));
    fireEvent.change(screen.getByLabelText(/密钥/), { target: { value: "example" } });
    fireEvent.change(screen.getByLabelText("倍率"), { target: { value: "-1" } });
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    await userEvent.click(screen.getByTestId("billing-mode-select"));
    await userEvent.click(await screen.findByRole("option", { name: "订阅包月" }));
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ billing_mode: "subscription", multiplier: undefined }));
  });

  it("discards all gateway model overrides when switching to subscription login", async () => {
    const submit = vi.fn();
    render(<AddCredentialModal open presets={presets} customSentinelId="__custom__" onSubmit={submit} onClose={vi.fn()}
      initial={{ model: "gateway", haiku_model: "haiku", sonnet_model: "sonnet", opus_model: "opus", subagent_model: "sub" }}
    />);
    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({
      auth_mode: "subscription", model: undefined, haiku_model: undefined, sonnet_model: undefined,
      opus_model: undefined, subagent_model: undefined,
    }));
  });

  it("renders custom config chip first", () => {
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    const chips = screen.getAllByTestId("preset-chip");
    expect(chips[0]).toHaveTextContent(/custom|自定义|Tuỳ chỉnh/i);
  });

  it("when preset chosen, base_url is shown and prefilled with messages_url", () => {
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    const baseUrlInput = screen.getByLabelText(
      /base[_ ]url|代理地址/i,
    ) as HTMLInputElement;
    expect(baseUrlInput).toBeInTheDocument();
    expect(baseUrlInput.value).toBe("https://api.deepseek.com/anthropic");
  });

  it("when custom chosen, base_url input shown and empty", () => {
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getAllByTestId("preset-chip")[0]);
    const input = screen.getByLabelText(
      /base[_ ]url|代理地址/i,
    ) as HTMLInputElement;
    expect(input).toBeInTheDocument();
    expect(input.value).toBe("");
  });

  it("preset submit payload uses preset_id only", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={onSubmit}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    fireEvent.change(screen.getByLabelText(/密钥/), {
      target: { value: "sk-test" },
    });
    fireEvent.click(screen.getByRole("button", { name: /add|添加|confirm/i }));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        preset_id: "deepseek",
        api_key: "sk-test",
        base_url: "https://api.deepseek.com/anthropic",
      }),
    );
  });

  it("preset chip prefill is not an override: discovery uses the preset discovery_url", async () => {
    const discover = vi.spyOn(API, "discoverAnthropicModels").mockResolvedValue({ models: [] });
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    fireEvent.change(screen.getByLabelText(/密钥/), {
      target: { value: "sk-test" },
    });
    fireEvent.click(screen.getByRole("button", { name: /获取模型列表|discover/i }));
    await waitFor(() =>
      expect(discover).toHaveBeenCalledWith({ base_url: "https://api.deepseek.com", api_key: "sk-test" }),
    );
  });

  it("a preset messages_url with only a trailing slash is still the preset default", async () => {
    const discover = vi.spyOn(API, "discoverAnthropicModels").mockResolvedValue({ models: [] });
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    fireEvent.change(screen.getByLabelText(/密钥/), {
      target: { value: "sk-test" },
    });
    fireEvent.change(screen.getByLabelText(/base[_ ]url|代理地址/i), {
      target: { value: "https://api.deepseek.com/anthropic/" },
    });
    fireEvent.click(screen.getByRole("button", { name: /获取模型列表|discover/i }));
    await waitFor(() =>
      expect(discover).toHaveBeenCalledWith({ base_url: "https://api.deepseek.com", api_key: "sk-test" }),
    );
  });

  it("a base_url the user edited overrides the preset discovery_url", async () => {
    const discover = vi.spyOn(API, "discoverAnthropicModels").mockResolvedValue({ models: [] });
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    fireEvent.change(screen.getByLabelText(/密钥/), {
      target: { value: "sk-test" },
    });
    fireEvent.change(screen.getByLabelText(/base[_ ]url|代理地址/i), {
      target: { value: "https://proxy.internal/anthropic" },
    });
    fireEvent.click(screen.getByRole("button", { name: /获取模型列表|discover/i }));
    await waitFor(() =>
      expect(discover).toHaveBeenCalledWith({ base_url: "https://proxy.internal/anthropic", api_key: "sk-test" }),
    );
  });

  it("get-api-key link rendered when preset has api_key_url", () => {
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    const link = screen.getByRole("link", {
      name: /get[_ ]api[_ ]key|获取/i,
    });
    expect(link).toHaveAttribute("href", "https://platform.deepseek.com/api_keys");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("calls onClose when Escape pressed", () => {
    const onClose = vi.fn();
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={onClose}
      />,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });

  it("shows submit error when onSubmit rejects", async () => {
    const onSubmit = vi.fn().mockRejectedValue(new Error("boom"));
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={onSubmit}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    fireEvent.change(
      screen.getByLabelText(/密钥/),
      { target: { value: "sk-test" } },
    );
    fireEvent.click(screen.getByRole("button", { name: /add|添加|confirm/i }));
    await waitFor(() => {
      expect(screen.getByText(/boom/)).toBeInTheDocument();
    });
  });

  it("overwrites displayName when switching preset (even if user edited)", () => {
    render(
      <AddCredentialModal
        open
        presets={presetsWithSecond}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    const nameInput = screen.getByLabelText(
      /display[_ ]name|显示名/i,
    ) as HTMLInputElement;
    expect(nameInput.value).toBe("DeepSeek");
    fireEvent.change(nameInput, { target: { value: "My Custom Name" } });
    expect(nameInput.value).toBe("My Custom Name");
    fireEvent.click(screen.getByRole("button", { name: /Moonshot/i }));
    expect(nameInput.value).toBe("Moonshot");
  });

  it("renders edit title when mode=edit", () => {
    render(
      <AddCredentialModal
        open
        mode="edit"
        presets={presets}
        customSentinelId="__custom__"
        initial={{
          preset_id: "deepseek",
          display_name: "DS Prod",
          base_url: "https://api.deepseek.com/anthropic",
          model: "deepseek-chat",
        }}
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("heading", { name: "编辑智能体接入" }),
    ).toBeInTheDocument();
  });

  it("does not require apiKey in edit mode and submits with empty key", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <AddCredentialModal
        open
        mode="edit"
        presets={presets}
        customSentinelId="__custom__"
        initial={{
          preset_id: "deepseek",
          display_name: "DS Prod",
          base_url: "https://api.deepseek.com/anthropic",
          model: "deepseek-chat",
        }}
        onSubmit={onSubmit}
        onClose={vi.fn()}
      />,
    );
    fireEvent.change(
      screen.getByLabelText(/display[_ ]name|显示名/i),
      { target: { value: "DS Prod 2" } },
    );
    const submitBtn = screen.getByRole("button", {
      name: /^save$|^保存$|^Lưu$/i,
    });
    expect(submitBtn).toBeEnabled();
    fireEvent.click(submitBtn);
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalled();
    });
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ api_key: "" }),
    );
  });

  it("disables submit in edit mode when no field changed", () => {
    render(
      <AddCredentialModal
        open
        mode="edit"
        presets={presets}
        customSentinelId="__custom__"
        initial={{
          preset_id: "deepseek",
          display_name: "DS Prod",
          base_url: "https://api.deepseek.com/anthropic",
          model: "deepseek-chat",
        }}
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    const submitBtn = screen.getByRole("button", {
      name: /^save$|^保存$|^Lưu$/i,
    });
    expect(submitBtn).toBeDisabled();
  });

  it("edits the multiplier: subscription gateways can save 0, invalid input blocks saving", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <AddCredentialModal
        open
        mode="edit"
        presets={presets}
        customSentinelId="__custom__"
        initial={{
          preset_id: "deepseek",
          display_name: "DS Prod",
          base_url: "https://api.deepseek.com/anthropic",
          multiplier: 1,
        }}
        onSubmit={onSubmit}
        onClose={vi.fn()}
      />,
    );
    const multiplier = screen.getByLabelText("倍率");
    const submitBtn = screen.getByRole("button", { name: "保存" });

    fireEvent.change(multiplier, { target: { value: "-1" } });
    expect(submitBtn).toBeDisabled();
    expect(multiplier).toHaveAccessibleDescription("倍率须为不小于 0 的数。");

    fireEvent.change(multiplier, { target: { value: "0" } });
    expect(submitBtn).toBeEnabled();
    fireEvent.click(submitBtn);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ multiplier: 0 })));
  });

  describe("import from provider", () => {
    const sampleProvider: import("@/types/custom-provider").CustomProviderInfo = {
      id: 42,
      display_name: "DeepSeek (Custom)",
      discovery_format: "openai",
      base_url: "https://api.deepseek.com",
      api_key_masked: "sk-abcd…1234",
      models: [],
      created_at: "2026-05-11T00:00:00Z",
      image_max_workers: null,
      video_max_workers: null,
      audio_max_workers: null,
    };

    it("hides import button when no custom providers configured", async () => {
      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );
      await waitFor(() => {
        expect(API.listCustomProviders).toHaveBeenCalled();
      });
      expect(screen.queryByTestId("import-from-provider")).not.toBeInTheDocument();
    });

    it("shows import button and lists providers when available", async () => {
      vi.spyOn(API, "listCustomProviders").mockResolvedValue({
        providers: [sampleProvider],
      });

      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );

      const btn = await screen.findByTestId("import-from-provider");
      fireEvent.click(btn);
      expect(await screen.findByTestId("import-provider-option")).toHaveTextContent(
        "DeepSeek (Custom)",
      );
    });

    const renderAndImport = async (onSubmit = vi.fn().mockResolvedValue(undefined)) => {
      vi.spyOn(API, "listCustomProviders").mockResolvedValue({
        providers: [sampleProvider],
      });
      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={onSubmit}
          onClose={vi.fn()}
        />,
      );
      fireEvent.click(await screen.findByTestId("import-from-provider"));
      fireEvent.click(await screen.findByTestId("import-provider-option"));
      return onSubmit;
    };

    const apiKeyInput = () =>
      screen.getByLabelText(/密钥/) as HTMLInputElement;

    it("prefills base_url and leaves the key to the server", async () => {
      await renderAndImport();

      const baseUrlInput = (await screen.findByLabelText(
        /base[_ ]url|代理地址/i,
      )) as HTMLInputElement;
      await waitFor(() => {
        expect(baseUrlInput.value).toBe("https://api.deepseek.com");
      });
      expect(apiKeyInput().value).toBe("");
      expect(apiKeyInput()).toBeDisabled();
      expect(apiKeyInput().placeholder).toMatch(/DeepSeek \(Custom\)/);
    });

    it("submits the provider id instead of an api_key", async () => {
      const onSubmit = await renderAndImport();

      const submit = screen.getByRole("button", { name: /^(add|添加)$/i });
      await waitFor(() => expect(submit).toBeEnabled());
      fireEvent.click(submit);

      await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
      const payload = onSubmit.mock.calls[0][0];
      expect(payload.from_custom_provider_id).toBe(42);
      expect(payload.preset_id).toBe("__custom__");
      expect(payload.base_url).toBeUndefined();
      expect(payload.api_key).toBeUndefined();
    });

    it("submits an edited base_url as an override", async () => {
      const onSubmit = await renderAndImport();

      const baseUrlInput = (await screen.findByLabelText(
        /base[_ ]url|代理地址/i,
      )) as HTMLInputElement;
      fireEvent.change(baseUrlInput, { target: { value: "https://api.deepseek.com/anthropic" } });
      const submit = screen.getByRole("button", { name: /^(add|添加)$/i });
      await waitFor(() => expect(submit).toBeEnabled());
      fireEvent.click(submit);

      await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
      const payload = onSubmit.mock.calls[0][0];
      expect(payload.from_custom_provider_id).toBe(42);
      expect(payload.base_url).toBe("https://api.deepseek.com/anthropic");
    });

    it("switching back to manual entry submits the typed key without the provider id", async () => {
      const onSubmit = await renderAndImport();

      fireEvent.click(await screen.findByTestId("api-key-manual-entry"));
      expect(apiKeyInput()).toBeEnabled();
      fireEvent.change(apiKeyInput(), { target: { value: "sk-typed" } });
      fireEvent.click(screen.getByRole("button", { name: /^(add|添加)$/i }));

      await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
      const payload = onSubmit.mock.calls[0][0];
      expect(payload.api_key).toBe("sk-typed");
      expect(payload.from_custom_provider_id).toBeUndefined();
    });

    it("choosing a preset leaves import mode", async () => {
      await renderAndImport();
      await waitFor(() => expect(apiKeyInput()).toBeDisabled());

      fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
      expect(apiKeyInput()).toBeEnabled();
    });

    it("does not show import button in edit mode", () => {
      vi.spyOn(API, "listCustomProviders").mockResolvedValue({
        providers: [sampleProvider],
      });

      render(
        <AddCredentialModal
          open
          mode="edit"
          presets={presets}
          customSentinelId="__custom__"
          initial={{ preset_id: "deepseek", display_name: "DS" }}
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );

      expect(API.listCustomProviders).not.toHaveBeenCalled();
      expect(screen.queryByTestId("import-from-provider")).not.toBeInTheDocument();
    });
  });

  describe("test connection (draft)", () => {
    const okResult = {
      overall: "ok" as const,
      messages_probe: { success: true, status_code: 200, latency_ms: 123, error: null },
      diagnosis: null,
      suggestion: null,
      messages_url: "https://api.deepseek.com/anthropic/v1/messages",
    };

    it("disabled until both base_url and api_key filled", () => {
      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );
      const btn = screen.getByTestId("test-connection");
      expect(btn).toBeDisabled();
    });

    it("calls testAgentConnectionDraft and renders TestResultPanel", async () => {
      const spy = vi.spyOn(API, "testAgentConnectionDraft").mockResolvedValue(okResult);
      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );
      fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
      fireEvent.change(
        screen.getByLabelText(/密钥/),
        { target: { value: "sk-test" } },
      );
      fireEvent.click(screen.getByTestId("test-connection"));
      await waitFor(() => {
        expect(spy).toHaveBeenCalledWith(
          expect.objectContaining({
            preset_id: "deepseek",
            base_url: "https://api.deepseek.com/anthropic",
            api_key: "sk-test",
          }),
        );
      });
      await screen.findByText(/test[_ ]ok|连通正常|Kết nối/i);
      const panel = within(screen.getByRole("status"));
      expect(panel.getByText("https://api.deepseek.com/anthropic/v1/messages")).toBeInTheDocument();
      expect(panel.queryByText(/发现端点|Discovery endpoint|Endpoint discovery/i)).not.toBeInTheDocument();
    });

    it.each(["protocol", "API key"])("discards a late result after changing the %s and keeps the new test pending", async (field) => {
      vi.mocked(API.listAgentProtocols).mockResolvedValue({
        protocols: [
          { protocol: "anthropic", default_engine_kind: "claude_code", supported_engine_kinds: ["claude_code"], available_engine_kinds: ["claude_code"], supports_presets: true },
          { protocol: "gemini", default_engine_kind: "pi", supported_engine_kinds: ["pi"], available_engine_kinds: ["pi"], supports_presets: false },
        ],
      });
      const first = createDeferred<typeof okResult>();
      const second = createDeferred<typeof okResult>();
      const testDraft = vi.spyOn(API, "testAgentConnectionDraft")
        .mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
      render(<AddCredentialModal open presets={presets} customSentinelId="__custom__" onSubmit={vi.fn()} onClose={vi.fn()} />);
      fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
      fireEvent.change(screen.getByLabelText(/密钥/), { target: { value: "example-key" } });
      const button = screen.getByTestId("test-connection");
      fireEvent.click(button);
      if (field === "protocol") {
        fireEvent.click(await screen.findByTestId("protocol-chip-gemini"));
      } else {
        fireEvent.change(screen.getByLabelText(/密钥/), { target: { value: "updated-key" } });
      }
      expect(button).toBeEnabled();
      fireEvent.click(button);
      expect(testDraft).toHaveBeenCalledTimes(2);
      await act(async () => first.resolve(okResult));
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
      expect(button).toBeDisabled();
      await act(async () => second.resolve({ ...okResult, messages_url: "https://example.com/new-result" }));
      expect(screen.getByRole("status")).toHaveTextContent("https://example.com/new-result");
      expect(button).toBeEnabled();
    });

    it("keeps the result when the parent re-renders with a new initial object", async () => {
      vi.spyOn(API, "testAgentConnectionDraft").mockResolvedValue(okResult);
      const props = { presets, customSentinelId: "__custom__", onSubmit: vi.fn(), onClose: vi.fn() };
      const { rerender } = render(<AddCredentialModal open {...props} initial={{}} />);
      fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
      fireEvent.change(screen.getByLabelText(/密钥/), { target: { value: "sk-test" } });
      fireEvent.click(screen.getByTestId("test-connection"));
      await screen.findByText(/test[_ ]ok|连通正常|Kết nối/i);

      rerender(<AddCredentialModal open {...props} initial={{}} />);
      expect(screen.getByText(/test[_ ]ok|连通正常|Kết nối/i)).toBeInTheDocument();
    });
  });

  describe("base_url 预览与拦截", () => {
    const fillBaseUrl = (value: string) => {
      fireEvent.change(screen.getByLabelText(/api[_ ]base[_ ]url|API 代理地址|Địa chỉ/i), {
        target: { value },
      });
    };

    const renderModal = () =>
      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );

    it("预览拼出的地址与运行时调用一致，不剥版本段", () => {
      renderModal();
      fillBaseUrl("https://api.deepseek.com/anthropic/v1");
      expect(
        screen.getByText("https://api.deepseek.com/anthropic/v1/v1/messages"),
      ).toBeInTheDocument();
    });

    it("带 query 的地址拦下测试与保存", () => {
      const testSpy = vi.spyOn(API, "testAgentConnectionDraft");
      const onSubmit = vi.fn();
      render(
        <AddCredentialModal
          open
          presets={presets}
          customSentinelId="__custom__"
          onSubmit={onSubmit}
          onClose={vi.fn()}
        />,
      );
      fillBaseUrl("https://relay.example.com/anthropic?api_key=sk-x");
      fireEvent.change(
        screen.getByLabelText(/密钥/),
        { target: { value: "sk-test" } },
      );

      expect(screen.getByTestId("test-connection")).toBeDisabled();
      expect(screen.getByRole("button", { name: /common:add|添加|Add|Thêm/i })).toBeDisabled();
      expect(testSpy).not.toHaveBeenCalled();
      expect(onSubmit).not.toHaveBeenCalled();
    });
  });

  it("the routing hint says blank tiers use the default model, except on the official Anthropic preset", () => {
    const official: PresetProvider = {
      ...presets[0],
      id: "anthropic-official",
      display_name: "Anthropic Official",
      icon_key: "Anthropic",
      default_model: "",
      suggested_models: [],
      is_recommended: false,
    };
    render(
      <AddCredentialModal
        open
        presets={[...presets, official]}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "高级模型路由" }));

    fireEvent.click(screen.getByRole("button", { name: /DeepSeek/i }));
    expect(screen.getByText(/留空则统一使用上方的默认模型/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Anthropic Official/i }));
    expect(screen.getByText(/留空的档位由 Claude Code 决定使用哪个模型/)).toBeInTheDocument();
    expect(screen.queryByText(/留空则统一使用上方的默认模型/)).not.toBeInTheDocument();
  });

  it("disables preset chips in edit mode", () => {
    render(
      <AddCredentialModal
        open
        mode="edit"
        presets={presetsWithSecond}
        customSentinelId="__custom__"
        initial={{
          preset_id: "deepseek",
          display_name: "DS",
        }}
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    const chips = screen.getAllByTestId("preset-chip");
    for (const chip of chips) {
      expect(chip).toBeDisabled();
    }
  });
});

describe("AddCredentialModal 模型下拉回退", () => {
  const arkPreset: PresetProvider[] = [
    {
      id: "ark-agent-plan",
      display_name: "Volcengine Ark Agent Plan",
      icon_key: "Volcengine",
      messages_url: "https://ark.cn-beijing.volces.com/api/plan",
      discovery_url: null,
      default_model: "doubao-seed-evolving",
      suggested_models: ["doubao-seed-evolving", "kimi-k3"],
      docs_url: null,
      api_key_url: "https://console.volcengine.com/ark",
      notes: null,
      api_key_pattern: null,
      is_recommended: false,
    },
  ];

  it("未发现模型时用预设的 suggested_models 作为候选", async () => {
    render(
      <AddCredentialModal
        open
        presets={arkPreset}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Volcengine Ark Agent Plan/i }));
    fireEvent.click(
      screen.getAllByRole("button", { name: "显示候选模型" })[0],
    );

    await waitFor(() => {
      expect(screen.getByRole("option", { name: "kimi-k3" })).toBeInTheDocument();
    });
    expect(screen.getByRole("option", { name: "doubao-seed-evolving" })).toBeInTheDocument();
  });

  it("sets the key and the model ID in monospace, and leaves the proxy URL proportional", () => {
    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByLabelText("上游 API 密钥")).toHaveClass("font-mono");
    expect(document.getElementById("cred-model")).toHaveClass("font-mono");
    expect(screen.getByLabelText(/代理地址/).closest(".font-mono")).toBeNull();
  });
});

describe("AddCredentialModal preset policy notice", () => {
  it("appends a subtle policy notice with official terms link for ark-agent-plan only, not ark-coding-plan", () => {
    const volcPresets: PresetProvider[] = [
      {
        id: "ark-agent-plan",
        display_name: "Volcengine Ark Agent Plan",
        icon_key: "Volcengine",
        messages_url: "https://ark.cn-beijing.volces.com/api/plan",
        discovery_url: null,
        default_model: "doubao-seed-evolving",
        suggested_models: ["doubao-seed-evolving", "kimi-k3"],
        docs_url: null,
        api_key_url: "https://console.volcengine.com/ark",
        notes: "按月订阅的豆包/火山方舟 Agent 套餐。",
        api_key_pattern: null,
        is_recommended: false,
      },
      {
        id: "ark-coding-plan",
        display_name: "Volcengine Ark Coding Plan",
        icon_key: "Volcengine",
        messages_url: "https://ark.cn-beijing.volces.com/api/coding",
        discovery_url: null,
        default_model: "doubao-seed-code",
        suggested_models: ["doubao-seed-code"],
        docs_url: null,
        api_key_url: "https://console.volcengine.com/ark",
        notes: "火山方舟 Coding Plan 套餐。",
        api_key_pattern: null,
        is_recommended: false,
      },
    ];

    render(
      <AddCredentialModal
        open
        presets={volcPresets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Volcengine Ark Agent Plan/i }));
    expect(screen.getByText("按月订阅的豆包/火山方舟 Agent 套餐。")).toBeInTheDocument();
    expect(screen.getByText(/上游 API 密钥仅限本人单席位使用，个人版含数据授权。/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "查看服务条款" });
    expect(link).toHaveAttribute(
      "href",
      "https://docs.volcengine.com/docs/ark/subscription-package-service-terms-conditions?lang=zh",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");

    fireEvent.click(screen.getByRole("button", { name: /Volcengine Ark Coding Plan/i }));
    expect(screen.getByText("火山方舟 Coding Plan 套餐。")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "查看服务条款" })).not.toBeInTheDocument();
  });
});

describe("AddCredentialModal multi-protocol routing and Codex OAuth", () => {
  it("routes all four wire protocols, hides engine override by default, and exposes protocol-specific override options in advanced section", async () => {
    vi.spyOn(API, "listAgentProtocols").mockResolvedValue({
      protocols: [
        { protocol: "anthropic", default_engine_kind: "claude_code", supported_engine_kinds: ["claude_code"], available_engine_kinds: ["claude_code"], supports_presets: true },
        { protocol: "openai_responses", default_engine_kind: "codex", supported_engine_kinds: ["codex", "pi"], available_engine_kinds: ["codex", "pi"], supports_presets: false },
        { protocol: "openai_chat", default_engine_kind: "pi", supported_engine_kinds: ["pi"], available_engine_kinds: ["pi"], supports_presets: false },
        { protocol: "gemini", default_engine_kind: "pi", supported_engine_kinds: ["pi"], available_engine_kinds: ["pi"], supports_presets: false },
      ],
    });
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={onSubmit}
        onClose={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("protocol-chip-openai_responses")).toBeInTheDocument();
      expect(screen.getByTestId("protocol-chip-openai_chat")).toBeInTheDocument();
      expect(screen.getByTestId("protocol-chip-gemini")).toBeInTheDocument();
    });

    expect(screen.queryByTestId("engine-override-select")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("protocol-chip-openai_responses"));
    fireEvent.change(screen.getByLabelText(/代理地址/), { target: { value: "https://api.openai.com/v1" } });
    fireEvent.change(screen.getByLabelText("上游 API 密钥"), { target: { value: "sk-openai-123" } });
    fireEvent.click(screen.getByRole("button", { name: "添加" }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_mode: "api_key",
        protocol: "openai_responses",
        engine_kind: undefined,
        base_url: "https://api.openai.com/v1",
      }),
    );
  });

  it("edits an OpenAI Responses connection using the available Pi engine", async () => {
    vi.mocked(API.listAgentProtocols).mockResolvedValue({
      protocols: [{ protocol: "openai_responses", default_engine_kind: "codex", supported_engine_kinds: ["codex", "pi"], available_engine_kinds: ["codex", "pi"], supports_presets: false }],
    });
    const onSubmit = vi.fn();
    render(<AddCredentialModal open mode="edit" presets={presets} customSentinelId="__custom__"
      initial={{ protocol: "openai_responses", engine_kind: "codex", base_url: "https://example.com/v1" }}
      onSubmit={onSubmit} onClose={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "高级模型路由" }));
    await userEvent.click(screen.getByTestId("engine-override-select"));
    expect(screen.queryByRole("option", { name: "Claude Code" })).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("option", { name: "Pi" }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ protocol: "openai_responses", engine_kind: "pi" }));
  });

  it("allows selecting Codex subscription engine and probes/submits codex engine_kind", async () => {
    const probeSpy = vi.spyOn(API, "probeAgentOAuth").mockImplementation(async (params) => ({
      engine_kind: params?.engine_kind ?? "claude_code",
      cli_installed: true,
      cli_path: `/usr/local/bin/${params?.engine_kind === "codex" ? "codex" : "claude"}`,
      cli_version: "1.0.0",
      logged_in: true,
      auth_method: params?.engine_kind === "codex" ? "chatgpt" : "claude.ai",
      account_ref: `${params?.engine_kind ?? "claude_code"}:acct1`,
      account_label: params?.engine_kind === "codex" ? "codex@example.com" : "claude@example.com",
      plan_tier: "plus",
      state_dir: null,
      limits: [],
      available_models: [],
    }));
    const onSubmit = vi.fn().mockResolvedValue(undefined);

    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={onSubmit}
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId("oauth-engine-codex"));

    await waitFor(() => {
      expect(probeSpy).toHaveBeenCalledWith(
        expect.objectContaining({ engine_kind: "codex" }),
        expect.anything(),
      );
      expect(screen.getByText(/codex@example.com/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_mode: "subscription",
        engine_kind: "codex",
        account_ref: "codex:acct1",
      }),
    );
  });
  it("shows the Codex device code through a translated hint instead of server prose", async () => {
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValue({
      engine_kind: "codex",
      cli_installed: true,
      cli_path: "/usr/local/bin/codex",
      cli_version: "1.0.0",
      logged_in: false,
      auth_method: null,
      account_ref: null,
      account_label: null,
      plan_tier: null,
      state_dir: null,
      limits: [],
      available_models: [],
    });
    vi.spyOn(API, "startAgentOAuthLogin").mockResolvedValue({
      login_id: "login-1",
      engine_kind: "codex",
      mode: "remote_callback",
      status: "pending",
      authorize_url: "https://auth.openai.com/codex/device",
      user_code: "ABCD-1234",
      account_ref: null,
      account_label: null,
      plan_tier: null,
      error: null,
    });
    vi.spyOn(API, "pollAgentOAuthLogin").mockImplementation(() => new Promise(() => {}));

    render(
      <AddCredentialModal
        open
        presets={presets}
        customSentinelId="__custom__"
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId("oauth-engine-codex"));
    fireEvent.click(await screen.findByRole("button", { name: "获取远程授权链接" }));

    expect(await screen.findByText("打开授权链接后输入一次性设备码：ABCD-1234")).toBeInTheDocument();
  });
});
