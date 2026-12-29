import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeTask } from "@/test/factories";
import { seedTasks } from "@/test/task-state";
import { AssetOriginalsField } from "./AssetOriginalsField";

const character = { projectName: "demo", assetType: "character" as const, name: "林夕", paths: ["alice.png"] };
const product = { projectName: "demo", assetType: "product", name: "杯子" } as const;

beforeEach(() => {
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
});

afterEach(() => {
  vi.restoreAllMocks();
  seedTasks([]);
  useAppStore.setState(useAppStore.getInitialState(), true);
});

it("用键盘清除角色原图，刷新后聚焦上传入口", async () => {
  const user = userEvent.setup();
  const update = vi.spyOn(API, "updateCharacter").mockResolvedValue({ success: true });
  const { rerender } = render(<AssetOriginalsField {...character} />);

  await user.tab();
  await user.tab();
  expect(screen.getByRole("button", { name: "移除「林夕」的原图" })).toHaveFocus();
  await user.keyboard("{Enter}");

  expect(update).toHaveBeenCalledWith("demo", "林夕", { reference_image: "" });
  expect(useProjectsStore.getState().refreshProject).toHaveBeenCalledWith("demo", { invalidateKeys: ["character:林夕"] });
  rerender(<AssetOriginalsField {...character} paths={[]} />);
  expect(screen.getByRole("button", { name: "上传原图" })).toHaveFocus();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
});

it.each([0, 1])("用键盘移除商品原图（索引 %i）后聚焦剩余的移除按钮", async (index) => {
  const user = userEvent.setup();
  vi.spyOn(API, "updateProjectProduct").mockResolvedValue({ success: true });
  const paths = ["a.png", "b.png"];
  const { rerender } = render(<AssetOriginalsField {...product} paths={paths} />);
  const buttons = screen.getAllByRole("button", { name: /移除/ });
  buttons[index].focus();
  await user.keyboard("{Enter}");
  rerender(<AssetOriginalsField {...product} paths={[paths[1 - index]]} />);
  expect(buttons[1 - index]).toHaveFocus();
});

it("移除期间仅在目标商品图的按钮上显示加载指示", async () => {
  const update = createDeferred<{ success: boolean }>();
  vi.spyOn(API, "updateProjectProduct").mockReturnValue(update.promise);
  render(<AssetOriginalsField {...product} paths={["a.png", "b.png"]} />);
  const [first, second] = screen.getAllByRole("button", { name: /移除/ });
  await userEvent.click(second);
  expect(second.querySelector(".animate-spin")).toBeInTheDocument();
  expect(first.querySelector(".animate-spin")).toBeNull();
  await act(async () => update.resolve({ success: true }));
  expect(second.querySelector(".animate-spin")).toBeNull();
});

it("移除中间的商品原图时保留两侧顺序，最后一张移除后清空列表", async () => {
  const user = userEvent.setup();
  const update = vi.spyOn(API, "updateProjectProduct").mockResolvedValue({ success: true });
  const { rerender } = render(<AssetOriginalsField {...product} paths={["a.png", "b.png", "c.png"]} />);

  await user.click(screen.getByRole("button", { name: "移除「杯子」的商品原图 2" }));
  expect(update).toHaveBeenCalledWith("demo", "杯子", { reference_images: ["a.png", "c.png"] });
  expect(useProjectsStore.getState().refreshProject).toHaveBeenCalledWith("demo", { invalidateKeys: ["product:杯子"] });

  rerender(<AssetOriginalsField {...product} paths={["c.png"]} />);
  await user.click(screen.getByRole("button", { name: "移除「杯子」的商品原图 1" }));
  expect(update).toHaveBeenLastCalledWith("demo", "杯子", { reference_images: [] });
  rerender(<AssetOriginalsField {...product} paths={[]} />);
  expect(screen.queryByRole("list")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "添加商品图" })).toBeEnabled();
});

it("前一张被移除后预览仍指向同一张图，当前图移除时关闭预览", async () => {
  const user = userEvent.setup();
  const { rerender } = render(<AssetOriginalsField {...product} paths={["a.png", "b.png", "c.png"]} />);
  await user.click(screen.getByRole("button", { name: /查看大图.*商品原图 2/ }));
  const dialog = within(await screen.findByRole("dialog"));

  rerender(<AssetOriginalsField {...product} paths={["b.png", "c.png"]} />);
  expect(dialog.getByRole("img", { name: "「杯子」的商品原图 1" })).toHaveAttribute("src", expect.stringContaining("b.png"));
  rerender(<AssetOriginalsField {...product} paths={["c.png"]} />);
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  rerender(<AssetOriginalsField {...product} paths={["b.png", "c.png"]} />);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("资产忙碌或正在上传时禁用移除", async () => {
  const upload = createDeferred<{ success: boolean }>();
  vi.spyOn(API, "uploadFile").mockReturnValue(upload.promise);
  const { rerender } = render(<AssetOriginalsField {...character} busy />);
  const remove = screen.getByRole("button", { name: /移除/ });
  expect(remove).toBeDisabled();

  rerender(<AssetOriginalsField {...character} />);
  await userEvent.upload(screen.getByLabelText("更换原图"), new File(["image"], "new.png", { type: "image/png" }));
  expect(remove).toBeDisabled();
  await act(async () => upload.resolve({ success: true }));
  expect(remove).toBeEnabled();
});

it("点击时复核角色的生成任务并提示占用", async () => {
  const update = vi.spyOn(API, "updateCharacter").mockResolvedValue({ success: true });
  render(<AssetOriginalsField {...character} />);
  seedTasks([makeTask({ project_name: "demo", task_type: "character", resource_id: "林夕", status: "running" })]);
  await userEvent.click(screen.getByRole("button", { name: /移除/ }));
  expect(update).not.toHaveBeenCalled();
  expect(useAppStore.getState().toast?.text).toContain("设定图正在生成");
});

it("移除期间锁定写入，失败后提示错误并允许重试", async () => {
  const update = createDeferred<{ success: boolean }>();
  vi.spyOn(API, "updateCharacter").mockReturnValue(update.promise);
  render(<AssetOriginalsField {...character} />);
  const remove = screen.getByRole("button", { name: /移除/ });
  await userEvent.click(remove);
  expect(remove).toBeDisabled();
  expect(screen.getByRole("button", { name: "更换原图" })).toBeDisabled();

  await act(async () => update.reject(new Error("保存失败")));
  expect(useAppStore.getState().toast).toMatchObject({ text: "保存失败", tone: "error" });
  expect(useProjectsStore.getState().refreshProject).not.toHaveBeenCalled();
  expect(remove).toBeEnabled();
});
