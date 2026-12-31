import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import type { ComfyuiEndpointDefinition, EndpointInputSource, EndpointPreviewResponse } from "@/types";
import { ComfyuiEndpointTestSection } from "./ComfyuiEndpointTestSection";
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

const target = { node: "1", class_type: "Example" };
const video: ComfyuiEndpointDefinition = {
  kind: "comfyui",
  schema_version: "1.0.0",
  media_type: "video",
  meta: makeDefinition().meta,
  workflow: {},
  bindings: { width: [target], height: [target], reference_images: [target], seed: [{ ...target, policy: "random" }] },
};

function section(definition: ComfyuiEndpointDefinition) {
  return <ComfyuiEndpointTestSection definition={definition} providers={[]} blocked={false} />;
}

it("drops the file when the corresponding ComfyUI slot disappears", async () => {
  const send = vi.spyOn(API, "previewEndpointRequest").mockResolvedValue(preview);
  const { rerender } = render(section(video));
  await userEvent.upload(screen.getByLabelText(/参考图/), file);
  const submit = screen.getByRole("button", { name: "渲染 /prompt 请求体" });
  await userEvent.click(submit);
  expect(send).toHaveBeenCalledWith(expect.anything(), { assets: { reference_images: [file] } });
  rerender(section({ ...video, bindings: {} }));
  rerender(section(video));
  await userEvent.click(submit);
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ credentials: { base_url: "", api_key: "" } }), { assets: {} });
});

it("keeps the preview's original conversion settings and resets the next request's resolution", async () => {
  const send = vi.spyOn(API, "previewEndpointRequest").mockResolvedValue({
    ...preview,
    conversions: {
      workflow_sha256: "test", aspect_ratio: "9:16", resolution: "720p", duration_seconds: 5,
      width: 720, height: 1280, duration: null, frames: 120, seed: 123, negative_prompt: "", dropped_nodes: [],
    },
  });
  const { rerender } = render(section(video));
  await userEvent.click(screen.getByLabelText("分辨率"));
  await userEvent.click(await screen.findByRole("option", { name: "720p" }));
  const submit = screen.getByRole("button", { name: "渲染 /prompt 请求体" });
  await userEvent.click(submit);
  expect(send.mock.calls[0][0].parameters.resolution).toBe("720p");
  rerender(section({ ...video, media_type: "image", bindings: { ...video.bindings, seed: [{ ...target, policy: "keep" }] } }));
  expect(screen.getByText("120 帧")).toBeVisible();
  expect(screen.getByText("random")).toBeVisible();
  await userEvent.click(submit);
  expect(send.mock.calls[1][0].parameters.resolution).toBeNull();
});
