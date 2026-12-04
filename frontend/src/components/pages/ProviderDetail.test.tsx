import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import type { ProviderConfigDetail } from "@/types";
import { ProviderDetail } from "./ProviderDetail";

function detailFor(language: string, maxWorkers = "2"): ProviderConfigDetail {
  return {
    id: "gemini-aistudio",
    display_name: language === "en" ? "Gemini AI Studio (EN)" : "Gemini AI Studio（中文）",
    description: "",
    status: "ready",
    media_types: ["video"],
    fields: [
      {
        key: "max_workers",
        label: "Max Workers",
        type: "number",
        required: false,
        is_set: true,
        value: maxWorkers,
      },
    ],
    supports_base_url: false,
    secret_fields: [],
    secret_field_groups: [],
  };
}

describe("ProviderDetail", () => {
  beforeEach(async () => {
    await act(async () => i18n.changeLanguage("zh"));
    vi.spyOn(API, "listCredentials").mockResolvedValue({ credentials: [] });
    vi.spyOn(API, "getProviderMultiplier").mockResolvedValue({ multiplier: 1, default: 1 });
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [], discoverable: false });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("refetches once on language change without discarding unsaved edits", async () => {
    const getDetail = vi
      .spyOn(API, "getProviderConfig")
      .mockImplementation(() => Promise.resolve(detailFor(i18n.language)));

    render(<ProviderDetail providerId="gemini-aistudio" />);
    await screen.findByText("Gemini AI Studio（中文）");
    expect(getDetail).toHaveBeenCalledTimes(1);

    const workers = screen.getByRole("spinbutton", { name: "Max Workers" });
    fireEvent.change(workers, { target: { value: "7" } });

    await act(async () => i18n.changeLanguage("en"));

    await screen.findByText("Gemini AI Studio (EN)");
    await waitFor(() => expect(getDetail).toHaveBeenCalledTimes(2));
    expect(workers).toHaveValue(7);
  });

  it("clears the load error once a language refetch succeeds", async () => {
    const getDetail = vi
      .spyOn(API, "getProviderConfig")
      .mockRejectedValueOnce(new Error("boom"))
      .mockImplementation(() => Promise.resolve(detailFor(i18n.language)));

    render(<ProviderDetail providerId="gemini-aistudio" />);
    await screen.findByText("boom");

    await act(async () => i18n.changeLanguage("en"));

    await screen.findByText("Gemini AI Studio (EN)");
    expect(screen.queryByText("boom")).not.toBeInTheDocument();
    expect(getDetail).toHaveBeenCalledTimes(2);
  });

  it("surfaces a language refetch failure when no detail is on screen yet", async () => {
    let resolveFirst: (detail: ProviderConfigDetail) => void = () => {};
    vi.spyOn(API, "getProviderConfig")
      .mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
      .mockRejectedValue(new Error("refetch failed"));

    render(<ProviderDetail providerId="gemini-aistudio" />);
    await act(async () => i18n.changeLanguage("en"));
    await act(async () => resolveFirst(detailFor("zh")));

    await screen.findByText("refetch failed");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("keeps a multiplier load failure when the detail arrives after it", async () => {
    const detail = createDeferred<ProviderConfigDetail>();
    vi.spyOn(API, "getProviderConfig")
      .mockImplementationOnce(() => detail.promise)
      .mockResolvedValue(detailFor("zh"));
    vi.mocked(API.getProviderMultiplier)
      .mockRejectedValueOnce(new Error("multiplier failed"))
      .mockResolvedValue({ multiplier: 1, default: 1 });

    render(<ProviderDetail providerId="gemini-aistudio" />);
    await screen.findByText("multiplier failed");
    await act(async () => detail.resolve(detailFor("zh")));

    expect(screen.getByText("multiplier failed")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("common:retry") }));
    await screen.findByText("Gemini AI Studio（中文）");
  });

  it("keeps the saved detail when a slower language refetch lands last", async () => {
    let resolveLanguage: (detail: ProviderConfigDetail) => void = () => {};
    vi.spyOn(API, "getProviderConfig")
      .mockResolvedValueOnce(detailFor("zh"))
      .mockImplementationOnce(() => new Promise((resolve) => (resolveLanguage = resolve)))
      .mockResolvedValueOnce(detailFor("en", "7"));
    vi.spyOn(API, "patchProviderConfig").mockResolvedValue(undefined);

    render(<ProviderDetail providerId="gemini-aistudio" />);
    await screen.findByText("Gemini AI Studio（中文）");
    fireEvent.change(screen.getByRole("spinbutton", { name: "Max Workers" }), {
      target: { value: "7" },
    });

    await act(async () => i18n.changeLanguage("en"));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("Gemini AI Studio (EN)");

    await act(async () => resolveLanguage(detailFor("en")));
    expect(screen.getByRole("spinbutton", { name: "Max Workers" })).toHaveValue(7);
  });

  it("refreshes the catalog after a credential change even if the detail refetch is aborted", async () => {
    vi.mocked(API.listCredentials).mockResolvedValue({
      credentials: [
        {
          id: 1,
          provider: "gemini-aistudio",
          name: "主号",
          api_key_masked: "AI***",
          credentials_filename: null,
          base_url: null,
          is_active: false,
          created_at: "2026-01-01T00:00:00Z",
        },
      ],
    });
    const detailRefetch = createDeferred<ProviderConfigDetail>();
    vi.spyOn(API, "getProviderConfig")
      .mockResolvedValueOnce(detailFor("zh"))
      .mockImplementationOnce(
        (_id, options) =>
          new Promise((_resolve, reject) => {
            options?.signal?.addEventListener("abort", () =>
              reject(new DOMException("Aborted", "AbortError")),
            );
            void detailRefetch.promise;
          }),
      )
      .mockImplementation(() => Promise.resolve(detailFor(i18n.language)));
    vi.spyOn(API, "activateCredential").mockResolvedValue(undefined);
    const onSaved = vi.fn();

    render(<ProviderDetail providerId="gemini-aistudio" onSaved={onSaved} />);
    fireEvent.click(await screen.findByRole("button", { name: "激活 主号" }));
    await waitFor(() => expect(API.activateCredential).toHaveBeenCalled());

    await act(async () => i18n.changeLanguage("en"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  });

  it("patches only the changed fields and clears emptied ones", async () => {
    const detail = detailFor("zh");
    detail.fields.push({ key: "gcs_bucket", label: "GCS Bucket", type: "text", required: false, is_set: true, value: "old" });
    vi.spyOn(API, "getProviderConfig").mockResolvedValue(detail);
    const patch = vi.spyOn(API, "patchProviderConfig").mockResolvedValue(undefined);

    render(<ProviderDetail providerId="gemini-aistudio" />);
    fireEvent.change(await screen.findByRole("textbox", { name: "GCS 存储桶" }), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(patch).toHaveBeenCalledWith("gemini-aistudio", { gcs_bucket: null }));
  });

  it("completes the save bookkeeping when the post-save refetch is superseded", async () => {
    vi.spyOn(API, "patchProviderConfig").mockResolvedValue(undefined);
    vi.spyOn(API, "getProviderConfig")
      .mockResolvedValueOnce(detailFor("zh"))
      .mockImplementationOnce(
        (_id, options) =>
          new Promise((_resolve, reject) => {
            options?.signal?.addEventListener("abort", () =>
              reject(new DOMException("Aborted", "AbortError")),
            );
          }),
      )
      .mockImplementation(() => Promise.resolve(detailFor(i18n.language)));
    const onSaved = vi.fn();

    render(<ProviderDetail providerId="gemini-aistudio" onSaved={onSaved} />);
    await screen.findByText("Gemini AI Studio（中文）");
    fireEvent.change(screen.getByRole("spinbutton", { name: "Max Workers" }), {
      target: { value: "7" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(API.getProviderConfig).toHaveBeenCalledTimes(2));

    await act(async () => i18n.changeLanguage("en"));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
    expect(screen.getByRole("spinbutton", { name: "Max Workers" })).toHaveValue(7);
  });

  it("saves the provider multiplier through the save bar and resets it when cleared", async () => {
    vi.spyOn(API, "getProviderConfig").mockImplementation(() => Promise.resolve(detailFor(i18n.language)));
    const patch = vi.spyOn(API, "patchProviderConfig").mockResolvedValue(undefined);
    const setMultiplier = vi
      .spyOn(API, "setProviderMultiplier")
      .mockResolvedValueOnce({ multiplier: 0.8, default: 1 })
      .mockResolvedValueOnce({ multiplier: 1, default: 1 });

    render(<ProviderDetail providerId="gemini-aistudio" />);
    const input = await screen.findByRole("textbox", { name: "倍率" });
    expect(input).toHaveValue("");

    fireEvent.change(input, { target: { value: "0.8" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(setMultiplier).toHaveBeenCalledWith("gemini-aistudio", 0.8));
    await waitFor(() => expect(screen.getByRole("button", { name: "保存" })).toBeDisabled());
    expect(input).toHaveValue("0.8");
    expect(patch).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(setMultiplier).toHaveBeenLastCalledWith("gemini-aistudio", null));
  });

  it("blocks saving an invalid multiplier", async () => {
    vi.spyOn(API, "getProviderConfig").mockImplementation(() => Promise.resolve(detailFor(i18n.language)));
    const setMultiplier = vi.spyOn(API, "setProviderMultiplier");

    render(<ProviderDetail providerId="gemini-aistudio" />);
    const input = await screen.findByRole("textbox", { name: "倍率" });
    fireEvent.change(input, { target: { value: "-1" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(input).toHaveAttribute("aria-invalid", "true"));
    expect(setMultiplier).not.toHaveBeenCalled();
  });

  it("renders a subtle policy notice with official terms link for ark-agent-plan only", async () => {
    const arkAgentDetail: ProviderConfigDetail = {
      ...detailFor("zh"),
      id: "ark-agent-plan",
      display_name: "火山方舟 Agent Plan",
      description: "火山方舟面向个人用户推出的订阅式大模型服务套餐，按积分计费。",
    };
    const arkPaygDetail: ProviderConfigDetail = {
      ...detailFor("zh"),
      id: "ark",
      display_name: "火山方舟",
      description: "字节跳动旗下火山引擎的大模型服务平台（MaaS）。",
    };
    vi.spyOn(API, "getProviderConfig").mockImplementation((id) =>
      Promise.resolve(id === "ark-agent-plan" ? arkAgentDetail : arkPaygDetail),
    );

    const { unmount } = render(<ProviderDetail providerId="ark-agent-plan" />);
    await screen.findByRole("heading", { name: "火山方舟 Agent Plan" });
    expect(screen.getByText(/火山方舟条款限定文本模型仅用于认可的 AI 工具/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "查看服务条款" });
    expect(link).toHaveAttribute(
      "href",
      "https://docs.volcengine.com/docs/ark/subscription-package-service-terms-conditions?lang=zh",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");

    unmount();

    render(<ProviderDetail providerId="ark" />);
    await screen.findByRole("heading", { name: "火山方舟" });
    expect(screen.queryByRole("link", { name: "查看服务条款" })).not.toBeInTheDocument();
  });

  it("renders workspace base URL label and hint for DashScope wan3_base_url", async () => {
    const dashscopeDetail: ProviderConfigDetail = {
      ...detailFor("zh"),
      id: "dashscope",
      display_name: "阿里百炼",
      fields: [
        {
          key: "wan3_base_url",
          label: "Workspace Base URL (Wan 3.0 / PixVerse / Vidu)",
          type: "url",
          required: false,
          is_set: false,
          value: "",
        },
      ],
    };
    vi.spyOn(API, "getProviderConfig").mockResolvedValue(dashscopeDetail);

    render(<ProviderDetail providerId="dashscope" />);
    const input = await screen.findByRole("textbox", { name: "业务空间接口地址（Wan 3.0 / PixVerse / Vidu）" });
    expect(input).toHaveAttribute("aria-describedby", "provider-field-wan3_base_url-hint");
    expect(screen.getByText(/北京地域业务空间地址/)).toBeInTheDocument();
  });
});
