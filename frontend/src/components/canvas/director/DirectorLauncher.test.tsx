import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { makeNarrationSegment } from "@/test/factories";
import { directorApi, type DirectorState } from "@/api/director";
import { useProjectsStore } from "@/stores/projects-store";
import { ShotDetail } from "../timeline/ShotDetail";

const props = {
  projectName: "sample", episode: 1, scriptFile: "episode_1.json",
  segment: makeNarrationSegment(), segmentId: "E1S01", contentMode: "narration" as const,
  aspectRatio: "9:16" as const, selectedIndex: 0, totalCount: 2,
  onPrev: vi.fn(), onNext: vi.fn(), onUpdatePrompt: vi.fn().mockResolvedValue(true),
};
const name = /3D 导演台/;
const original = useProjectsStore.getState().currentProjectData;
const applied = {
  schema_version: 1 as const, scene_digest: "scene", image_digest: "png", camera_id: "wide", aspect_ratio: "9:16", mapping: [],
};
const state: DirectorState = {
  aspect_ratio: "9:16", binding_token: "b", revision: 1, scene_digest: "scene", applied,
  assets: [], invalid_assets: [], script_fingerprint: "fp",
  scene: { schema_version: 1, aspect_ratio: "9:16", objects: [], active_camera_id: "wide",
    cameras: [{ id: "wide", position: [0, 1, 4], vertical_fov: 45, look_at: { point: [0, 1, 0] } }] },
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  useProjectsStore.setState({ currentProjectData: original });
});

describe("3D 导演台", () => {
  it.each([{ generation_mode: "reference_video" as const }, { grid_storyboard: true }])("不提供其他路线入口 %o", (flags) => {
    useProjectsStore.setState({ currentProjectData: {
      title: "P", episodes: [], style: "", content_mode: "narration", characters: {}, ...flags,
    } });
    render(<ShotDetail {...props} />);
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });

  it("功能关闭时仍可读、移除已有构图，移除用原剧本指纹并按集刷新", async () => {
    vi.stubEnv("VITE_DIRECTOR_ENABLED", "0");
    const get = vi.spyOn(directorApi, "getScene").mockResolvedValue(state);
    const imageUrl = "/api/v1/projects/sample/episodes/1/shots/E1S01/director/applied/image/png.png";
    vi.spyOn(directorApi, "getApplied").mockResolvedValue({ scene: state.scene!, image_url: imageUrl });
    const image = vi.fn().mockResolvedValue(new Response(new Blob(["png"], { type: "image/png" })));
    vi.stubGlobal("fetch", image);
    const revoke = vi.fn();
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = () => "blob:composition";
      static revokeObjectURL = revoke;
    });
    const remove = vi.spyOn(directorApi, "remove").mockResolvedValue({ ...state, applied: null });
    const refresh = vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
    const segment = { ...props.segment, composition_ref: applied };
    const { unmount } = render(<ShotDetail {...props} segment={segment} />);
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(await screen.findByRole("img", { name: "已应用构图" })).toHaveAttribute("src", "blob:composition");
    expect(image).toHaveBeenCalledWith(imageUrl, expect.objectContaining({ headers: expect.any(Headers) }));
    expect(get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "移除构图" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith({ projectName: "sample", episode: 1, resourceId: "E1S01" }, "fp"));
    expect(refresh).toHaveBeenCalledWith("sample", { scope: { episodes: [1] } });
    unmount();
    expect(revoke).toHaveBeenCalledWith("blob:composition");
  });

  it("只为可编辑的普通正式分镜开放，打开前不加载片场或 WebGL", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const context = vi.spyOn(HTMLCanvasElement.prototype, "getContext");
    const { rerender } = render(<ShotDetail {...props} />);
    expect(screen.getByRole("button", { name })).toBeEnabled();
    expect(fetch).not.toHaveBeenCalled();
    expect(context).not.toHaveBeenCalled();
    rerender(<ShotDetail {...props} onUpdatePrompt={undefined} />);
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    rerender(<ShotDetail {...props} scriptFile={undefined} />);
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    rerender(<ShotDetail {...props} contentMode="ad" />);
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });

  it("分镜保存失败时保留修改，不打开片场", async () => {
    const save = vi.fn().mockRejectedValue(new Error("保存失败"));
    render(<ShotDetail {...props} onUpdatePrompt={save} />);
    fireEvent.change(screen.getByDisplayValue("雨夜街道"), { target: { value: "黎明" } });
    fireEvent.click(screen.getByRole("button", { name }));
    expect(await screen.findByRole("alert")).toHaveTextContent("保存失败");
    expect(screen.getByDisplayValue("黎明")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("退出后焦点回到入口，切换分镜不保留旧工作区", async () => {
    vi.spyOn(directorApi, "getScene").mockResolvedValue({ ...state, applied: null });
    const { rerender } = render(<ShotDetail {...props} />);
    const launch = screen.getByRole("button", { name });
    launch.focus();
    fireEvent.click(launch);
    expect(await screen.findByRole("dialog", { name })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    await waitFor(() => expect(launch).toHaveFocus());
    fireEvent.click(launch);
    expect(await screen.findByRole("dialog", { name })).toBeInTheDocument();
    rerender(<ShotDetail {...props} segmentId="E1S02" />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
