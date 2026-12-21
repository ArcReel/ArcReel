import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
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

  it("starts child reads before configuration resolves and consumes each request once", async () => {
    let resolve!: (detail: ProviderConfigDetail) => void;
    vi.spyOn(API, "getProviderConfig").mockImplementation(() => new Promise((done) => { resolve = done; }));
    render(<ProviderDetail providerId="gemini-aistudio" />);
    expect(API.listCredentials).toHaveBeenCalledTimes(1);
    expect(API.listProviderModels).toHaveBeenCalledTimes(1);
    await act(async () => resolve(detailFor("zh")));
    await screen.findByText("Gemini AI Studio（中文）");
    expect(API.listCredentials).toHaveBeenCalledTimes(1);
    expect(API.listProviderModels).toHaveBeenCalledTimes(1);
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
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument());
    expect(screen.getByRole("spinbutton", { name: "Max Workers" })).toHaveValue(7);
  });

  it("starts collapsed at defaults and blocks saving an invalid multiplier", async () => {
    vi.spyOn(API, "getProviderConfig").mockResolvedValue({ ...detailFor("zh"), fields: [] });
    const setMultiplier = vi.spyOn(API, "setProviderMultiplier");

    render(<ProviderDetail providerId="gemini-aistudio" />);
    const advanced = await screen.findByRole("button", { name: /高级配置.*默认倍率 1×/ });
    expect(advanced).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    fireEvent.click(advanced);
    const input = await screen.findByRole("textbox", { name: "倍率" });
    fireEvent.change(input, { target: { value: "-1" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(input).toHaveAttribute("aria-invalid", "true"));
    expect(setMultiplier).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(input).toHaveValue("");
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  });
});
