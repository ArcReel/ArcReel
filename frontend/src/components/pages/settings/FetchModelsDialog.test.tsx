import type { ComponentProps } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import type { FetchedProviderModel, FetchProviderModelsResponse } from "@/types";
import { FetchModelsDialog, type FetchSelection } from "./FetchModelsDialog";

function fetched(overrides: Partial<FetchedProviderModel> & Pick<FetchedProviderModel, "model_id">): FetchedProviderModel {
  return {
    display_name: overrides.model_id,
    media_type: "text",
    recognized: false,
    model_key: null,
    matched_entry: null,
    endpoint: null,
    endpoint_by_media_type: null,
    is_default: false,
    ...overrides,
  };
}

const RESPONSE: FetchProviderModelsResponse = {
  not_applicable: false,
  reason: null,
  models: [
    fetched({
      model_id: "gpt-5.5",
      display_name: "GPT-5.5",
      recognized: true,
      model_key: "gpt-5.5",
      matched_entry: { maker: "openai", name: "gpt-5.5", media_type: "text", display_name: "GPT-5.5", priced: true },
    }),
    fetched({ model_id: "already-there", recognized: true, model_key: "already-there" }),
    fetched({ model_id: "relay-mystery" }),
    fetched({
      model_id: "GPT-5.5-relay",
      display_name: "GPT-5.5",
      matched_entry: { maker: "openai", name: "gpt-5.5", media_type: "text", display_name: "GPT-5.5", priced: true },
    }),
    fetched({
      model_id: "free-tier-model",
      display_name: "Free Tier",
      matched_entry: { maker: "acme", name: "free-tier", media_type: "text", display_name: "Free Tier", priced: false },
    }),
    fetched({
      model_id: "veo-3.1-generate-preview",
      display_name: "Veo 3.1",
      media_type: "video",
      recognized: true,
      model_key: "veo-3.1-generate-preview",
      matched_entry: { maker: "google", name: "veo-3.1", media_type: "video", display_name: "Veo 3.1", priced: true },
    }),
  ],
};

function renderDialog(
  load: (signal: AbortSignal) => Promise<FetchProviderModelsResponse>,
  extra?: Partial<Pick<ComponentProps<typeof FetchModelsDialog>, "protocol" | "isAdded">>,
) {
  const onAdd = vi.fn(async (selections: FetchSelection[]) => selections.map(() => null));
  const onOpenChange = vi.fn();
  render(
    <FetchModelsDialog
      open
      onOpenChange={onOpenChange}
      providerName="中转站"
      load={load}
      isAdded={extra?.isAdded ?? ((m) => m.model_id === "already-there")}
      protocol={extra?.protocol}
      onAdd={onAdd}
    />,
  );
  return { onAdd, onOpenChange };
}

describe("FetchModelsDialog", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("groups models into official, catalog-matched, and unlisted without changing default checked semantics", async () => {
    renderDialog(async () => RESPONSE);

    const official = await screen.findByRole("region", { name: /官方供应商模型/ });
    const catalogMatched = screen.getByRole("region", { name: /目录名匹配/ });
    const unlisted = screen.getByRole("region", { name: /未收录/ });

    expect(within(official).getByRole("checkbox", { name: /gpt-5\.5/ })).toBeChecked();
    expect(within(official).getByRole("checkbox", { name: /veo-3\.1-generate-preview/ })).toBeChecked();
    expect(within(catalogMatched).getByRole("checkbox", { name: /GPT-5\.5-relay/ })).not.toBeChecked();
    expect(within(catalogMatched).getByRole("checkbox", { name: /free-tier-model/ })).not.toBeChecked();
    expect(within(unlisted).getByRole("checkbox", { name: /relay-mystery/ })).not.toBeChecked();
    expect(within(unlisted).getByText("可以为这些模型选择对应模型。")).toBeInTheDocument();
    expect(screen.queryByText("already-there")).not.toBeInTheDocument();
    expect(screen.getByText("另有 1 个已添加的模型未列出。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "添加 2 个模型" })).toBeEnabled();
  });

  it("keeps custom provider catalog-matched models checked by default while grouping them under catalog-matched", async () => {
    renderDialog(async () => ({
      not_applicable: false,
      reason: null,
      models: [
        fetched({
          model_id: "openai/gpt-5.5",
          recognized: true,
          model_key: null,
          matched_entry: { maker: "openai", name: "gpt-5.5", media_type: "text", display_name: "GPT-5.5", priced: true },
        }),
        fetched({ model_id: "house-chat", recognized: false, model_key: null, matched_entry: null }),
      ],
    }));

    const catalogMatched = await screen.findByRole("region", { name: /目录名匹配/ });
    const unlisted = screen.getByRole("region", { name: /未收录/ });
    expect(screen.queryByRole("region", { name: /官方供应商模型/ })).not.toBeInTheDocument();
    expect(within(catalogMatched).getByRole("checkbox", { name: /openai\/gpt-5\.5/ })).toBeChecked();
    expect(within(unlisted).getByRole("checkbox", { name: /house-chat/ })).not.toBeChecked();
  });

  it("flags only unrecognized rows whose name maps to no entry or to an unpriced entry as unpriced", async () => {
    renderDialog(async () => RESPONSE);

    const official = await screen.findByRole("region", { name: /官方供应商模型/ });
    const catalogMatched = screen.getByRole("region", { name: /目录名匹配/ });
    const unlisted = screen.getByRole("region", { name: /未收录/ });
    const flag = "调用费用会记为未定价";

    const mysteryRow = within(unlisted).getByRole("checkbox", { name: /relay-mystery/ }).closest("li") as HTMLElement;
    const freeTierRow = within(catalogMatched).getByRole("checkbox", { name: /free-tier-model/ }).closest("li") as HTMLElement;
    const pricedRow = within(catalogMatched).getByRole("checkbox", { name: /GPT-5\.5-relay/ }).closest("li") as HTMLElement;

    expect(within(mysteryRow).getByText(flag)).toBeInTheDocument();
    expect(within(freeTierRow).getByText(flag)).toBeInTheDocument();
    expect(within(pricedRow).getByText("GPT-5.5（文本）")).toBeInTheDocument();
    expect(within(pricedRow).queryByText(flag)).not.toBeInTheDocument();
    expect(within(official).queryByText(flag)).not.toBeInTheDocument();
  });

  it("searches by API model ID or display name and filters by effective modality after manual catalog binding", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "searchCatalogEntries").mockResolvedValue({
      entries: [{ maker: "openai", name: "gpt-image-2", media_type: "image", display_name: "GPT Image 2", discontinued: false }],
    });
    const { onAdd, onOpenChange } = renderDialog(async () => RESPONSE);

    const searchInput = await screen.findByPlaceholderText("搜索 API 模型 ID 或显示名称");
    await user.type(searchInput, "Veo 3.1");
    expect(screen.getByRole("checkbox", { name: /veo-3\.1-generate-preview/ })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /relay-mystery/ })).not.toBeInTheDocument();
    expect(screen.getByText("已勾选的模型中有 1 个被当前筛选隐藏，添加时仍会一并包含。")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "清空搜索词" }));
    expect(screen.getByRole("checkbox", { name: /relay-mystery/ })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "为 relay-mystery 选择对应模型" }));
    await user.click(await screen.findByRole("option", { name: /GPT Image 2/ }));
    expect(screen.getByRole("checkbox", { name: /relay-mystery/ })).toBeChecked();

    const filterGroup = screen.getByRole("group", { name: "按模态筛选" });
    await user.click(within(filterGroup).getByRole("button", { name: /图片/ }));
    expect(screen.getByRole("checkbox", { name: /relay-mystery/ })).toBeChecked();
    expect(screen.queryByRole("checkbox", { name: /gpt-5\.5/ })).not.toBeInTheDocument();
    expect(screen.getByText("已勾选的模型中有 2 个被当前筛选隐藏，添加时仍会一并包含。")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "添加 3 个模型" }));

    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    const [selections] = onAdd.mock.calls[0];
    expect(selections).toHaveLength(3);
    const mystery = selections.find((s) => s.model.model_id === "relay-mystery");
    expect(mystery?.binding).toMatchObject({ maker: "openai", name: "gpt-image-2" });
    expect(mystery?.mediaType).toBe("image");
    expect(selections.find((s) => s.model.model_id === "gpt-5.5")?.binding).toBeNull();
    expect(selections.find((s) => s.model.model_id === "veo-3.1-generate-preview")).toBeDefined();
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("preserves composite row keys for amphibious models across filter switches", async () => {
    const user = userEvent.setup();
    const { onAdd } = renderDialog(
      async () => ({
        not_applicable: false,
        reason: null,
        models: [
          fetched({
            model_id: "kling-v3-omni",
            display_name: "Kling V3 Omni",
            media_type: "image",
            recognized: true,
            model_key: "kling-v3-omni-image",
            matched_entry: { maker: "kling", name: "kling-v3-omni", media_type: "image", display_name: "Kling V3 Omni", priced: true },
          }),
          fetched({
            model_id: "kling-v3-omni",
            display_name: "Kling V3 Omni",
            media_type: "video",
            recognized: true,
            model_key: "kling-v3-omni",
            matched_entry: { maker: "kling", name: "kling-v3-omni", media_type: "video", display_name: "Kling V3 Omni", priced: true },
          }),
        ],
      }),
      { isAdded: () => false },
    );

    const filterGroup = await screen.findByRole("group", { name: "按模态筛选" });
    await user.click(within(filterGroup).getByRole("button", { name: /图片/ }));
    const imageCheckbox = screen.getByRole("checkbox", { name: /kling-v3-omni/ });
    expect(imageCheckbox).toBeChecked();
    await user.click(imageCheckbox);
    expect(imageCheckbox).not.toBeChecked();
    expect(screen.getByText("已勾选的模型中有 1 个被当前筛选隐藏，添加时仍会一并包含。")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "添加 1 个模型" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    expect(onAdd.mock.calls[0][0].map((s) => s.model.model_key)).toEqual(["kling-v3-omni"]);
  });

  it("renders partial-failure warnings without blocking selection of models from successful regions", async () => {
    renderDialog(async () => ({
      ...RESPONSE,
      warnings: [
        {
          location: "us-central1",
          error_code: "timeout",
          message: "区域 us-central1 获取模型失败，当前列表仅包含其他成功区域的模型。列表可见仅表示该区域可发现，不代表运行时默认区域可直接调用。",
        },
      ],
    }));

    expect(await screen.findByText("部分区域获取失败")).toBeInTheDocument();
    expect(screen.getByText(/区域 us-central1 获取模型失败/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /gpt-5\.5/ })).toBeChecked();
  });

  it("shows why fetching failed and fetches again on retry", async () => {
    const user = userEvent.setup();
    const load = vi
      .fn<(signal: AbortSignal) => Promise<FetchProviderModelsResponse>>()
      .mockRejectedValueOnce(new Error("401 invalid api key"))
      .mockResolvedValue(RESPONSE);
    renderDialog(load);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("获取模型列表失败。请检查接口地址与密钥后重试。");
    expect(alert).toHaveTextContent("401 invalid api key");

    await user.click(within(alert).getByRole("button", { name: "重试" }));

    expect(await screen.findByRole("checkbox", { name: /gpt-5\.5/ })).toBeChecked();
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("keeps a row that failed to add and says why", async () => {
    const user = userEvent.setup();
    const onAdd = vi.fn(async (selections: FetchSelection[]) =>
      selections.map((s) => (s.model.model_id === "gpt-5.5" ? "模型「gpt-5.5」已在这个供应商的模型列表中" : null)),
    );
    render(
      <FetchModelsDialog
        open
        onOpenChange={vi.fn()}
        providerName="中转站"
        load={async () => RESPONSE}
        isAdded={() => false}
        onAdd={onAdd}
      />,
    );

    await user.click(await screen.findByRole("button", { name: "添加 3 个模型" }));

    expect(await screen.findByText("添加失败：模型「gpt-5.5」已在这个供应商的模型列表中")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /gpt-5\.5/ })).toBeChecked();
  });

  it("clears active filters when a hidden selected model fails to add so its error is visible", async () => {
    const user = userEvent.setup();
    const onAdd = vi.fn(async (selections: FetchSelection[]) =>
      selections.map((s) => (s.model.model_id === "veo-3.1-generate-preview" ? "模型「veo-3.1」添加失败" : null)),
    );
    render(
      <FetchModelsDialog
        open
        onOpenChange={vi.fn()}
        providerName="中转站"
        load={async () => RESPONSE}
        isAdded={() => false}
        onAdd={onAdd}
      />,
    );

    await screen.findByText("gpt-5.5");
    await user.click(screen.getByRole("button", { name: /文本/ }));
    expect(screen.queryByText("veo-3.1-generate-preview")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "添加 3 个模型" }));
    expect(await screen.findByText("添加失败：模型「veo-3.1」添加失败")).toBeInTheDocument();
    expect(screen.getByText("veo-3.1-generate-preview")).toBeInTheDocument();
  });

  it("clears filters switched while onAdd is in flight so failed rows are not hidden by a stale closure", async () => {
    const user = userEvent.setup();
    let resolveAdd!: (errors: (string | null)[]) => void;
    const onAdd = vi.fn(
      (_selections: FetchSelection[]) =>
        new Promise<(string | null)[]>((resolve) => {
          resolveAdd = resolve;
        }),
    );
    render(
      <FetchModelsDialog
        open
        onOpenChange={vi.fn()}
        providerName="中转站"
        load={async () => RESPONSE}
        isAdded={() => false}
        onAdd={onAdd}
      />,
    );

    await screen.findByText("gpt-5.5");
    await user.click(screen.getByRole("button", { name: "添加 3 个模型" }));
    await user.click(screen.getByRole("button", { name: /文本/ }));
    expect(screen.queryByText("veo-3.1-generate-preview")).not.toBeInTheDocument();

    const [selections] = onAdd.mock.calls[0];
    resolveAdd(selections.map((s) => (s.model.model_id === "veo-3.1-generate-preview" ? "视频添加失败" : null)));

    expect(await screen.findByText("添加失败：视频添加失败")).toBeInTheDocument();
    expect(screen.getByText("veo-3.1-generate-preview")).toBeInTheDocument();
  });
});
