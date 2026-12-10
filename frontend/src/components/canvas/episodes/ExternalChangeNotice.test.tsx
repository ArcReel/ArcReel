import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { ExternalSourceChange, SourceFileImpact } from "@/types";

import { ExternalChangeNotice } from "./ExternalChangeNotice";

const NO_IMPACT: SourceFileImpact = {
  shifted: [],
  changed_with_products: [],
  changed_without_products: [],
  retired: [],
  removed: [],
  kind_stale: [],
};

const CHANGED: ExternalSourceChange = {
  source_file: "source/上卷.txt",
  impact: { ...NO_IMPACT, changed_without_products: [1], text: "原文有变化、还没有产物，标为「原文已重新规划」：下山" },
  revision: "r1",
  problem: null,
};

describe("ExternalChangeNotice", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useAppStore.setState(useAppStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  });

  it("asks again when the list changed since the view was loaded", async () => {
    const accept = vi
      .spyOn(API, "acceptExternalSourceChange")
      .mockResolvedValueOnce({
        status: "confirmation_required",
        impact: { ...NO_IMPACT, removed: [2], text: "原文整段被删、还没有产物，直接移除：雨夜" },
        revision: "r2",
      })
      .mockResolvedValueOnce({ status: "applied", impact: { ...NO_IMPACT, removed: [2] } });
    render(<ExternalChangeNotice projectName="demo" changes={[CHANGED]} onLocate={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: "更新分集账本" }));
    expect(await screen.findByText("原文整段被删、还没有产物，直接移除：雨夜")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "更新分集账本" }).at(-1)!);

    await waitFor(() => expect(accept).toHaveBeenCalledTimes(2));
    expect(accept.mock.calls[1]).toEqual(["demo", "上卷.txt", "r2"]);
  });
});
