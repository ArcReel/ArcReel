import { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { useAssistantStore } from "@/stores/assistant-store";
import { materialsApi } from "@/api/materials";
import { projectsApi } from "@/api/projects";
import { createDeferred } from "@/test/deferred";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import type { ProjectStyle } from "./model/project-settings-form";
import { ProjectStyleCard } from "./ProjectStyleCard";

afterEach(() => {
  vi.restoreAllMocks();
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
});

const reference = { kind: "custom", preview: "/style.png", description: "", file: null } as const;
const field = () => screen.getByRole("textbox", { name: "风格描述" });
const edit = (value: string) => fireEvent.change(field(), { target: { value } });
const button = (name: string) => screen.getByRole("button", { name });

function openCard(initial: ProjectStyle) {
  const context = { location: { project: "demo" }, openSession: vi.fn() } as unknown as StudioContextValue;
  const agent = { sendMessage: vi.fn().mockResolvedValue(true) } as unknown as AssistantSessionApi;
  useAssistantStore.setState({ currentSessionId: "style-session" });
  function Editor() {
    const [style, setStyle] = useState(initial);
    return <ProjectStyleCard value={style} onChange={setStyle} />;
  }
  render(<StudioContext.Provider value={context}>
    <StudioAgentContext.Provider value={agent}><Editor /></StudioAgentContext.Provider>
  </StudioContext.Provider>);
  return { context, agent };
}

it("authors text without an image and preserves it through upload and removal", () => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:style");
  openCard({ kind: "none" });
  fireEvent.click(button("自定义风格"));
  edit("胶片颗粒");
  expect(screen.getByText("当前使用自定义风格")).toBeVisible();
  expect(screen.getByText("纯文字")).toBeVisible();
  expect(screen.queryByText("胶片颗粒", { selector: "p" })).not.toBeInTheDocument();
  fireEvent.click(button("预设模板"));
  expect(screen.getByText("胶片颗粒")).toBeVisible();
  fireEvent.click(button("自定义风格"));
  fireEvent.change(screen.getByLabelText("上传风格参考图"), { target: { files: [new File([], "demo.png")] } });
  expect(field()).toHaveValue("胶片颗粒");
  expect(screen.getByText("参考图待上传")).toBeVisible();
  expect(screen.queryByRole("button", { name: "AI 提炼风格描述" })).not.toBeInTheDocument();
  fireEvent.click(button("移除风格参考图"));
  expect(field()).toHaveValue("胶片颗粒");
  fireEvent.click(button("清除风格"));
  expect(field()).toHaveValue("");
  expect(screen.getByText("未设置风格")).toBeVisible();
});

it("keeps the preset visible until the user drops an image, and supports replacing it", () => {
  vi.spyOn(URL, "createObjectURL").mockReturnValueOnce("blob:first").mockReturnValueOnce("blob:second");
  openCard({ kind: "template", templateId: "live_premium_drama" });
  fireEvent.click(button("自定义风格"));
  expect(screen.getByText("精品短剧")).toBeVisible();
  fireEvent.drop(button("上传参考图"), { dataTransfer: { files: [new File(["a"], "first.png")] } });
  expect(screen.getByRole("img", { name: "风格参考图" })).toHaveAttribute("src", "blob:first");
  edit("水墨");
  const input = screen.getByLabelText("上传风格参考图");
  const open = vi.spyOn(input, "click");
  fireEvent.click(button("更换图片"));
  expect(open).toHaveBeenCalled();
  fireEvent.change(input, { target: { files: [new File(["b"], "second.jpg")] } });
  expect(screen.getByRole("img", { name: "风格参考图" })).toHaveAttribute("src", "blob:second");
  expect(field()).toHaveValue("水墨");
});

it("fills an empty draft on request without involving the Agent and allows further edits", async () => {
  const describe = vi.spyOn(projectsApi, "describeStyleImage").mockResolvedValue({ style_description: "水彩" });
  const { context, agent } = openCard(reference);
  expect(screen.getByText("含参考图")).toBeVisible();
  expect(describe).not.toHaveBeenCalled();
  fireEvent.click(button("AI 提炼风格描述"));
  await waitFor(() => expect(field()).toHaveValue("水彩"));
  expect(describe).toHaveBeenCalledWith("demo");
  edit("蓝色水彩");
  fireEvent.click(button("移除风格参考图"));
  expect(field()).toHaveValue("蓝色水彩");
  expect(agent.sendMessage).not.toHaveBeenCalled();
  expect(context.openSession).not.toHaveBeenCalled();
});

it.each([["取消", "手写"], ["替换", "水彩"], ["追加", "手写\n水彩"]])(
  "protects existing text until the user chooses %s", async (choice, result) => {
    vi.spyOn(projectsApi, "describeStyleImage").mockResolvedValue({ style_description: "水彩" });
    openCard({ ...reference, description: "手写" });
    fireEvent.click(button("AI 提炼风格描述"));
    expect(await screen.findByRole("alert")).toHaveTextContent("水彩");
    expect(field()).toHaveValue("手写");
    fireEvent.click(button(choice));
    expect(field()).toHaveValue(result);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  },
);

it("protects text entered while extraction is in flight", async () => {
  const pending = createDeferred<{ style_description: string }>();
  vi.spyOn(projectsApi, "describeStyleImage").mockReturnValue(pending.promise);
  openCard(reference);
  fireEvent.click(button("AI 提炼风格描述"));
  edit("手写");
  await act(async () => pending.resolve({ style_description: "水彩" }));
  expect(field()).toHaveValue("手写");
  expect(screen.getByRole("alert")).toHaveTextContent("水彩");
});

it("ignores a late extraction once the reference has been removed", async () => {
  const pending = createDeferred<{ style_description: string }>();
  vi.spyOn(projectsApi, "describeStyleImage").mockReturnValue(pending.promise);
  openCard(reference);
  fireEvent.click(button("AI 提炼风格描述"));
  fireEvent.click(button("移除风格参考图"));
  edit("新的描述");
  await act(async () => pending.resolve({ style_description: "旧图" }));
  expect(field()).toHaveValue("新的描述");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("img", { name: "风格参考图" })).not.toBeInTheDocument();
});

it("keeps description filled while a material library image is still downloading", async () => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:picked");
  const extract = createDeferred<{ style_description: string }>();
  const download = createDeferred<File>();
  vi.spyOn(projectsApi, "describeStyleImage").mockReturnValue(extract.promise);
  vi.spyOn(materialsApi, "list").mockResolvedValue({
    items: [{
      id: "m1",
      scope: "project",
      name: "参考图",
      media_type: "image",
      relative_path: "materials/picked.png",
      extension: ".png",
      content_version_id: "v1",
      content_digest: "sha256:abc",
      size_bytes: 4,
      width: 100,
      height: 100,
      duration_seconds: null,
      has_audio: null,
      loudness_lufs: null,
      source_kind: "upload",
      source_detail: null,
      prompt: null,
      generation_params: null,
      favorite: false,
      created_at: "2026-12-24T00:00:00Z",
      updated_at: "2026-12-24T00:00:00Z",
    }],
    total: 1,
    limit: 60,
    offset: 0,
  });
  vi.spyOn(materialsApi, "file").mockReturnValue(download.promise);

  openCard(reference);
  fireEvent.click(button("AI 提炼风格描述"));
  fireEvent.click(button("从素材库选择"));
  fireEvent.click(await screen.findByRole("button", { name: /参考图/ }));

  await act(async () => extract.resolve({ style_description: "水彩" }));
  expect(screen.getByRole("textbox", { name: "风格描述", hidden: true })).toHaveValue("水彩");

  await act(async () => download.resolve(new File(["img"], "picked.png", { type: "image/png" })));
  expect(field()).toHaveValue("水彩");
  expect(screen.getByRole("img", { name: "风格参考图" })).toHaveAttribute("src", "blob:picked");
});
