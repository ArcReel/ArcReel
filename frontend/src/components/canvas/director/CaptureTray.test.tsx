import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { initialScene } from "./layout-presets";
import { actorMapping, setPose } from "./scene-model";
import { CaptureTray } from "./CaptureTray";

const scene = initialScene("16:9", ["林晚"]);
const candidate = {
  scene, digest: "s", fingerprint: "fp", url: "blob:local", image: new Blob(), mapping: actorMapping(scene),
  preview: { reference_count: 3, warnings: ["当前模型只支持两张参考图"] },
};
const props = {
  candidates: [candidate], digest: "s", scene, restore: vi.fn(), remove: vi.fn(), apply: vi.fn(), disabled: false,
};

it("展示拍摄时映射和服务端的图数、警告，显式确认后才应用", () => {
  render(<CaptureTray {...props} />);
  expect(screen.getByText(/林晚/)).toBeInTheDocument();
  expect(screen.getByText(/3/)).toBeInTheDocument();
  expect(screen.getByText("当前模型只支持两张参考图")).toBeInTheDocument();
  expect(props.apply).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "应用到分镜" }));
  expect(props.apply).toHaveBeenCalledWith(candidate);
});

it("改动场景或摘要不匹配时只能恢复原场景，不能用旧图应用新绑定", () => {
  const { rerender } = render(<CaptureTray {...props} scene={setPose(scene, scene.objects[0].id, "sit")} />);
  expect(screen.queryByRole("button", { name: "应用到分镜" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "恢复拍摄时的片场" }));
  expect(props.restore).toHaveBeenCalledWith(candidate);
  rerender(<CaptureTray {...props} digest="other" />);
  expect(screen.queryByRole("button", { name: "应用到分镜" })).not.toBeInTheDocument();
});
