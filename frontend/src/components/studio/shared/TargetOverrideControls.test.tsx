import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import type { ProviderInfo } from "@/types";
import { TargetCatalog, TargetOverrideControls } from "./TargetOverrideControls";

afterEach(() => vi.restoreAllMocks());

it("switches capabilities with the model and clears both overrides without changing the project", async () => {
  const user = userEvent.setup();
  const save = vi.fn();
  vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [{
    id: "p", models: { fixed: { resolutions: ["720p"] }, flexible: { resolutions: ["1K", "2K"] } },
  } as unknown as ProviderInfo] });
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  function Editor() {
    const [value, set] = useState({});
    return <TargetCatalog><TargetOverrideControls media="image" disabled={false} value={value}
      options={{ image_backends: ["p/fixed", "p/flexible"], video_backends: [], text_backends: [] }}
      defaultModel="p/fixed" patch={fields => { save(fields); set({ ...value, ...fields }); }} /></TargetCatalog>;
  }
  render(<Editor />);
  expect(await screen.findByText("720p")).toBeVisible();
  expect(screen.queryByLabelText("分辨率")).not.toBeInTheDocument();
  await user.click(screen.getByLabelText("图像模型"));
  await user.click(await screen.findByRole("option", { name: /flexible/ }));
  expect(save).toHaveBeenCalledWith({ image_model: "p/flexible" });
  await user.click(screen.getByRole("combobox", { name: "分辨率" }));
  await user.click(await screen.findByRole("option", { name: "2K" }));
  expect(save).toHaveBeenCalledWith({ image_resolution: "2K" });
  await user.click(screen.getByRole("button", { name: "恢复跟随项目" }));
  expect(save).toHaveBeenLastCalledWith({ image_model: null, image_resolution: null });
  expect(screen.getByText("720p")).toBeVisible();
});
