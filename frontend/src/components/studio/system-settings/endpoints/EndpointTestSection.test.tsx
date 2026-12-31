import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import type { EndpointInputSource, EndpointPreviewResponse } from "@/types";
import { EndpointTestSection } from "./EndpointTestSection";
import { makeDefinition } from "./endpoints-section-test-utils";

const request = { method: "GET", url: "/", headers: {}, body: null };
const preview: EndpointPreviewResponse = { submit: request, poll: request, result: null, conversions: null };
const file = new File(["test"], "image.png", { type: "image/png" });

it("requires a fresh file after a required source is removed and added back", async () => {
  const section = (source: EndpointInputSource) => (
    <EndpointTestSection providers={[]} definition={makeDefinition({
      inputs: { first: { source, encoding: "data_uri", required: true } },
    })} />
  );
  const { rerender } = render(section("start_image"));
  fireEvent.change(screen.getAllByLabelText("模型")[0], { target: { value: "m" } });
  await userEvent.upload(screen.getByLabelText(/首帧图片/), file);
  const start = screen.getByRole("button", { name: "开始试生成" });
  expect(start).toBeEnabled();
  rerender(section("end_image"));
  rerender(section("start_image"));
  expect(start).toBeDisabled();
  const send = vi.spyOn(API, "previewEndpointRequest").mockResolvedValue(preview);
  await userEvent.click(screen.getByRole("button", { name: "预览" }));
  expect(send).toHaveBeenCalledWith(expect.objectContaining({ credentials: undefined }), { assets: {} });
});
