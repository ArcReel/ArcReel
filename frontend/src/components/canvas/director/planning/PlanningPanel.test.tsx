import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Vector3 } from "three";
import { afterEach, expect, it, vi } from "vitest";
import type { DirectorState } from "@/api/director";
import { apiTransport } from "@/api/transport";
import type { DirectorScene } from "@/types/director";
import pair from "../../../../../../tests/fixtures/director/two-person.json";
import { shootingCamera } from "../camera-model";
import { PlanningPanel } from "./PlanningPanel";

const scene = pair as DirectorScene;
const state: DirectorState = {
  binding_token: "bound", revision: 2, script_fingerprint: "script", aspect_ratio: "16:9",
  assets: ["林晚", "顾辰"], invalid_assets: [], scene, scene_digest: "digest", applied: null,
};
const props = {
  scene, state, previousId: "E1S01", edit: vi.fn(),
  shot: { projectName: "Demo 1", episode: 1, resourceId: "E1S02" },
};
const result = {
  binding_token: "bound", revision: 2, script_fingerprint: "script", stale: false,
  compared_previous: true, warnings: [{ code: "axis_crossed", subjects: state.assets }],
  scene: { ...scene, objects: [scene.objects[0]] },
};
const button = (name: string) => screen.getByRole("button", { name });

afterEach(() => {
  vi.restoreAllMocks();
  props.edit.mockClear();
});

it("与服务端共用双人样例的投影坐标和反侧机位约定", () => {
  const camera = shootingCamera(scene);
  const point = new Vector3(-1, 1, 0);
  expect(point.clone().project(camera).x).toBeCloseTo(-0.38338046, 7);
  expect(point.clone().project(camera).y).toBeCloseTo(0);
  expect(-point.clone().applyMatrix4(camera.matrixWorldInverse).z).toBeCloseTo(4.03112887, 7);
  const reverse = structuredClone(scene);
  reverse.cameras[0].position[2] = -4;
  expect(point.project(shootingCamera(reverse)).x).toBeCloseTo(0.38338046, 7);
});

it("免费模板先对比；允许保留越轴，仅修改本地编辑历史", async () => {
  const request = vi.spyOn(apiTransport, "request").mockResolvedValue(result);
  render(<PlanningPanel {...props} />);
  expect(button("三人错位提案")).toBeDisabled();
  fireEvent.click(button("单人提案"));
  expect(await screen.findByText(/越过对话轴线/)).toBeInTheDocument();
  expect(request).toHaveBeenCalledWith("/projects/Demo%201/episodes/1/shots/E1S02/director/propose",
    expect.objectContaining({ body: JSON.stringify({ template: "single" }) }));
  expect(props.edit).not.toHaveBeenCalled();
  fireEvent.click(button("采用提案"));
  expect(props.edit).toHaveBeenCalledWith(result.scene);
  expect(request).toHaveBeenCalledTimes(1);
});

it("确认前不发付费请求，等待期间的本地编辑使提案只能对比", async () => {
  let finish!: (value: unknown) => void;
  const request = vi.spyOn(apiTransport, "request").mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  const { rerender } = render(<PlanningPanel {...props} />);
  fireEvent.click(button("文本模型提案"));
  expect(screen.getByText(/可能收费/)).toBeInTheDocument();
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(button("确认调用文本模型"));
  expect(request.mock.calls[0][0]).toMatch(/\/propose\/text$/);
  expect(JSON.parse(String(request.mock.calls[0][1]?.body))).toEqual({
    confirmed: true, include_previous: false, expected_revision: 2,
    binding_token: "bound", expected_script_fingerprint: "script",
  });
  rerender(<PlanningPanel {...props} scene={{ ...scene, objects: [] }} />);
  finish(result);
  expect(await screen.findByText(/仅供对比/)).toBeInTheDocument();
  expect(button("采用提案")).toBeDisabled();
  expect(props.edit).not.toHaveBeenCalled();
});

it.each([{ stale: true }, { revision: 3 }, { binding_token: "rebound" }, { script_fingerprint: "changed" }])(
  "拒绝采用不匹配的服务端版本 %o", async (change) => {
    vi.spyOn(apiTransport, "request").mockResolvedValue({ ...result, ...change });
    render(<PlanningPanel {...props} />);
    fireEvent.click(button("双人对话提案"));
    await waitFor(() => expect(button("采用提案")).toBeDisabled());
    expect(props.edit).not.toHaveBeenCalled();
  },
);

it("检查当前构图没有采用按钮，切镜后清空旧提示", async () => {
  const request = vi.spyOn(apiTransport, "request").mockResolvedValue(result);
  const { rerender } = render(<PlanningPanel {...props} />);
  fireEvent.click(button("检查连续性"));
  expect(await screen.findByText(/越过对话轴线/)).toBeInTheDocument();
  expect(request.mock.calls[0][0]).toMatch(/\/continuity$/);
  expect(screen.queryByRole("button", { name: "采用提案" })).not.toBeInTheDocument();
  rerender(<PlanningPanel {...props} shot={{ ...props.shot, resourceId: "E1S03" }} />);
  expect(screen.queryByText(/越过对话轴线/)).not.toBeInTheDocument();
});
