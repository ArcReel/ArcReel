import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { API } from "@/api";
import type { CatalogEntryHit } from "@/types";
import { CatalogEntryPicker } from "./CatalogEntryPicker";

function hit(over: Partial<CatalogEntryHit> & Pick<CatalogEntryHit, "name" | "display_name">): CatalogEntryHit {
  return { maker: "openai", media_type: "text", discontinued: false, ...over };
}

const CATALOG: CatalogEntryHit[] = [
  hit({ name: "gpt-5.5", display_name: "GPT-5.5" }),
  hit({ name: "gpt-image-2", display_name: "GPT Image 2", media_type: "image" }),
  hit({ name: "kling-v3-omni", display_name: "可灵 v3 Omni", maker: "kuaishou", media_type: "video" }),
  hit({ name: "gpt-4o", display_name: "GPT-4o", discontinued: true }),
];

function renderPicker(props: { mediaType?: CatalogEntryHit["media_type"] } = {}) {
  const onSelect = vi.fn();
  const onOpenChange = vi.fn();
  render(<CatalogEntryPicker open onOpenChange={onOpenChange} onSelect={onSelect} {...props} />);
  return { onSelect, onOpenChange };
}

describe("CatalogEntryPicker", () => {
  let search: MockInstance<typeof API.searchCatalogEntries>;

  beforeEach(() => {
    vi.restoreAllMocks();
    search = vi.spyOn(API, "searchCatalogEntries").mockImplementation(async ({ q = "", mediaType } = {}) => ({
      entries: CATALOG.filter(
        (e) =>
          (!mediaType || e.media_type === mediaType) &&
          (!q || `${e.name} ${e.display_name}`.toLowerCase().includes(q.toLowerCase())),
      ),
    }));
  });

  it("keeps the previous results unselectable until the new search returns", async () => {
    const user = userEvent.setup();
    const { onSelect } = renderPicker({ mediaType: "image" });
    const stale = await screen.findByRole("option", { name: /GPT Image 2/ });
    search.mockImplementationOnce(() => new Promise(() => {}));

    await user.click(screen.getByRole("button", { name: "视频" }));

    await waitFor(() => expect(stale).toHaveAttribute("aria-disabled", "true"));
    await user.click(stale);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("keeps the previous results unselectable while the typed query is still debouncing", async () => {
    const user = userEvent.setup();
    renderPicker({ mediaType: "text" });
    const stale = await screen.findByRole("option", { name: /GPT-5.5/ });

    await user.type(screen.getByPlaceholderText("搜索模型名称"), "4o");

    expect(stale).toHaveAttribute("aria-disabled", "true");
    await waitFor(() =>
      expect(screen.getByRole("option", { name: /GPT-4o/ })).not.toHaveAttribute("aria-disabled", "true"),
    );
  });
});
