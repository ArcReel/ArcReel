import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { CHAT_ENDPOINT } from "@/test/endpoints";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type {
  CustomProviderInfo,
  EndpointDescriptor,
  ProviderMultiplierInfo,
} from "@/types";
import { model, provider } from "./customProviderFormFixtures";
import { CustomProviderForm } from "./CustomProviderForm";

const VIDEO_ENDPOINT: EndpointDescriptor = {
  ...CHAT_ENDPOINT,
  key: "newapi-video",
  media_type: "video",
  display_name: "视频生成",
  request_path_template: "/v1/video/generations",
  end_image_capable: true,
};

async function renderExisting(existing: CustomProviderInfo, providerMultiplier?: ProviderMultiplierInfo) {
  render(<CustomProviderForm existing={existing} providerMultiplier={providerMultiplier} onSaved={vi.fn()} />);
  await waitFor(() => expect(useEndpointCatalogStore.getState().initialized).toBe(true));
}

function renderNew(onSaved = vi.fn()) {
  render(<CustomProviderForm onSaved={onSaved} />);
  fireEvent.change(screen.getByLabelText("名称"), { target: { value: "我的中转站" } });
  fireEvent.change(screen.getByLabelText("接口地址"), { target: { value: "https://api.example.invalid" } });
  fireEvent.change(screen.getByLabelText("密钥"), { target: { value: "sk-live" } });
  return onSaved;
}

function addModelRow(modelId: string) {
  fireEvent.click(screen.getByRole("button", { name: "手动添加模型" }));
  fireEvent.change(screen.getByRole("textbox", { name: "模型 ID" }), { target: { value: modelId } });
}


function save() {
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
}

describe("CustomProviderForm（计费）", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [CHAT_ENDPOINT, VIDEO_ENDPOINT] });
    vi.spyOn(API, "fullUpdateCustomProvider").mockResolvedValue(provider([]));
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [], discoverable: false });
    vi.spyOn(API, "setProviderMultiplier").mockImplementation((_, multiplier) =>
      Promise.resolve({ multiplier: multiplier ?? 1, default: 1 }),
    );
    vi.spyOn(API, "createCustomProvider").mockRejectedValue(new Error("unexpected create"));
  });

  describe("模型倍率", () => {

    it.each(["-1", "abc", "1e3", ""])("rejects %j as a multiplier and blocks the save", async (text) => {
      renderNew();
      addModelRow("gpt-4o");

      fireEvent.change(screen.getByRole("textbox", { name: "模型倍率" }), { target: { value: text } });

      expect(screen.getByRole("textbox", { name: "模型倍率" })).toHaveAttribute("aria-invalid", "true");
      expect(screen.getByText("倍率须为不小于 0 的数。")).toBeInTheDocument();
      save();
      expect(await screen.findByRole("alert")).toHaveTextContent("模型倍率须为不小于 0 的数");
      expect(API.createCustomProvider).not.toHaveBeenCalled();
    });
  });

  describe("供应商倍率", () => {
    function providerMultiplierInput() {
      return screen.getByRole("textbox", { name: "供应商倍率" });
    }

    it("writes an edited value through the provider multiplier endpoint", async () => {
      await renderExisting(provider([model(1, "gpt-4o")]), { multiplier: 0.9, default: 1 });

      fireEvent.change(providerMultiplierInput(), { target: { value: "0.7" } });
      save();

      await waitFor(() => expect(API.setProviderMultiplier).toHaveBeenCalledWith("custom-3", 0.7));
      expect(API.fullUpdateCustomProvider).toHaveBeenCalled();
    });

    it("resets to the default when the input is cleared", async () => {
      await renderExisting(provider([model(1, "gpt-4o")]), { multiplier: 0.9, default: 1 });

      fireEvent.change(providerMultiplierInput(), { target: { value: "" } });
      save();

      await waitFor(() => expect(API.setProviderMultiplier).toHaveBeenCalledWith("custom-3", null));
    });

    it("reports a partial save when the multiplier fails after the provider was saved", async () => {
      vi.mocked(API.setProviderMultiplier).mockRejectedValue(new Error("网关拒绝"));
      await renderExisting(provider([model(1, "gpt-4o")]), { multiplier: 1, default: 1 });

      fireEvent.change(providerMultiplierInput(), { target: { value: "0.5" } });
      save();

      expect(await screen.findByRole("alert")).toHaveTextContent("供应商已保存，供应商倍率未保存：网关拒绝");
      expect(providerMultiplierInput()).toHaveValue("0.5");
      expect(screen.getByRole("button", { name: "保存" })).toBeEnabled();
    });

    it("still hands over a created provider when its multiplier fails to save", async () => {
      const onSaved = vi.fn();
      vi.mocked(API.createCustomProvider).mockResolvedValue({ ...provider([]), id: 12 });
      vi.mocked(API.setProviderMultiplier).mockRejectedValue(new Error("网关拒绝"));
      renderNew(onSaved);
      addModelRow("gpt-4o");
      fireEvent.change(providerMultiplierInput(), { target: { value: "0.5" } });

      save();

      await waitFor(() => expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ id: 12 })));
      expect(API.setProviderMultiplier).toHaveBeenCalledWith("custom-12", 0.5);
      expect(useAppStore.getState().toast?.text).toBe(
        "供应商已创建，供应商倍率未保存：网关拒绝。请在供应商详情里重新填写。",
      );
    });
  });
});
