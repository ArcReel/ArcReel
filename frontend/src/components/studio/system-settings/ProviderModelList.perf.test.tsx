import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import i18n from "@/i18n";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { makeProviderModelItem } from "@/test/factories";
import type { ProviderModelItem } from "@/types";
import * as ProviderModelFlagsModule from "./ProviderModelFlags";
import { ProviderModelList } from "./ProviderModelList";

function makeModels(count: number): ProviderModelItem[] {
  return Array.from({ length: count }, (_, i) =>
    makeProviderModelItem({
      model_id: `vendor-${(i % 20) + 1}/model-${String(i + 1).padStart(3, "0")}`,
      display_name: `Model ${String(i + 1).padStart(3, "0")}`,
      media_type: i % 2 === 0 ? "text" : "image",
      official: false,
      enabled: i % 3 !== 0,
    }),
  );
}

describe("ProviderModelList & ModelBatchBar performance regressions", () => {
  beforeEach(async () => {
    await act(async () => i18n.changeLanguage("zh"));
  });

  afterEach(() => {
    vi.restoreAllMocks();
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
  });

  it("re-renders only the toggled row (not all 500 rows) on single-row checkbox click", async () => {
    const models = makeModels(500);
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: false });
    const flagsSpy = vi.spyOn(ProviderModelFlagsModule, "ProviderModelFlags");

    let commits = 0;
    render(
      <Profiler
        id="provider-model-list"
        onRender={() => {
          commits += 1;
        }}
      >
        <ProviderModelList providerId="acme" providerName="Acme" />
      </Profiler>,
    );

    await screen.findByText("Model 500");
    const firstRow = screen.getByText("Model 001").closest("li")!;
    expect(firstRow.style.contentVisibility).toBe("auto");
    expect(firstRow.style.containIntrinsicSize).toBe("auto 60px");

    flagsSpy.mockClear();
    commits = 0;

    fireEvent.click(screen.getByRole("checkbox", { name: "勾选「Model 001」" }));

    expect(commits).toBeGreaterThanOrEqual(1);
    // Only the single toggled row should re-render; the other 499 memoized rows stay untouched.
    expect(flagsSpy).toHaveBeenCalledTimes(1);
  });

  it("skips rendering the deletable model list inside ModelBatchBar until confirmation dialog opens", async () => {
    const user = userEvent.setup();
    const models = makeModels(120);
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: false });

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    await screen.findByText("Model 120");

    fireEvent.click(screen.getByRole("checkbox", { name: "全选筛选结果" }));
    expect(screen.getByRole("button", { name: "删除（120）" })).toBeEnabled();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();

    // Opening the confirmation dialog renders the full deletable list on demand.
    await user.click(screen.getByRole("button", { name: "删除（120）" }));
    const dialog = await screen.findByRole("alertdialog");
    const items = within(dialog).getAllByRole("listitem");
    expect(items).toHaveLength(120);
    expect(items[0]).toHaveTextContent("vendor-1/model-001");

    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });
  });
});
