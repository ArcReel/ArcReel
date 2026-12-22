import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import "@/i18n";

import { CompactionMarker } from "./CompactionMarker";

describe("CompactionMarker", () => {
  it.each([undefined, "", "  "])("shows only a localized separator for summary %j", (summary) => {
    const { container } = render(<CompactionMarker summary={summary} />);

    expect(screen.getByText("上下文已压缩")).toBeVisible();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
    expect(screen.queryByText("Context compacted.")).not.toBeInTheDocument();
  });

  it("reveals the engine summary on click", async () => {
    render(<CompactionMarker summary="  保留了分镜表  " />);

    expect(screen.queryByText("保留了分镜表")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "上下文已压缩" }));
    expect(await screen.findByText("保留了分镜表")).toBeVisible();
  });
});
