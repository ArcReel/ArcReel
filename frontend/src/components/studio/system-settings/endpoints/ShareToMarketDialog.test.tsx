import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import { ShareToMarketDialog } from "./ShareToMarketDialog";

it("clears a replacement icon error when removing the original icon", async () => {
  vi.spyOn(API, "checkMarketSubmission").mockResolvedValue({ diagnostics: [] });
  render(<ShareToMarketDialog endpointId={7} initialSlug="demo" onClose={vi.fn()} onSubmitted={vi.fn()} />);
  const input = screen.getByTestId("market-share-icon-input");
  const icon = { name: "icon.png", arrayBuffer: async () => new ArrayBuffer(1) };
  fireEvent.change(input, { target: { files: [icon] } });
  const remove = await screen.findByRole("button", { name: "移除图标" });
  fireEvent.change(input, { target: { files: [new File([], "invalid.txt")] } });
  expect(screen.getByText(/图标只支持/)).toBeVisible();
  fireEvent.click(remove);
  expect(screen.queryByText(/图标只支持/)).not.toBeInTheDocument();
});
