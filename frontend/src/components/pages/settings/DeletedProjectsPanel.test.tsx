import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { studioProjectPath } from "@/components/studio/studio-location";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import { DeletedProjectsPanel } from "./DeletedProjectsPanel";

const deletedDemo = {
  id: "demo#deleted-20261020T080000Z",
  name: "demo",
  title: "Old",
  deleted_at: "2026-10-20T08:00:00+00:00",
  expires_at: "2026-11-19T08:00:00+00:00",
  size: 3 * 1024 * 1024,
};

const other = { ...deletedDemo, id: "other#deleted", name: "other", title: "Other" };

function renderPanel() {
  const location = memoryLocation({ path: "/app/settings", record: true });
  render(
    <Router hook={location.hook}>
      <Route path="/app/settings">
        <DeletedProjectsPanel openHref={studioProjectPath} />
      </Route>
    </Router>,
  );
  return { location };
}

describe("DeletedProjectsPanel", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("原名被占用时按服务端给的新名字恢复，结果行可以打开恢复出的项目", async () => {
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockResolvedValue({ name: "demo-2" });
    renderPanel();
    const user = userEvent.setup();

    expect(await screen.findByText(/占用 3\.0 MB$/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复「Old」" }));

    expect(API.restoreDeletedProject).toHaveBeenCalledWith("demo#deleted-20261020T080000Z");
    const result = await screen.findByRole("status");
    expect(result).toHaveTextContent("原名已被占用，「Old」已恢复为 demo-2");
    expect(within(result).getByRole("link", { name: "打开 demo-2" })).toHaveAttribute("href", "/app/studio/demo-2");
    expect(await screen.findByText("没有已删除项目")).toBeInTheDocument();
  });

  it("恢复中切走再回来时同一行仍锁定，完成后刷新列表并可打开新项目", async () => {
    const list = vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo], retention_days: 30 });
    const restore = createDeferred<{ name: string }>();
    vi.spyOn(API, "restoreDeletedProject").mockReturnValue(restore.promise);
    const { location } = renderPanel();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "恢复「Old」" }));
    act(() => location.navigate("/app/studio"));
    act(() => location.navigate("/app/settings"));
    expect.soft(await screen.findByRole("button", { name: "恢复「Old」" })).toBeDisabled();
    expect.soft(screen.getByRole("button", { name: "彻底删除「Old」" })).toBeDisabled();

    list.mockResolvedValue({ projects: [other], retention_days: 30 });
    await act(async () => restore.resolve({ name: "demo-2" }));
    expect(await screen.findByRole("button", { name: "恢复「Other」" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "恢复「Old」" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "打开 demo-2" })).toHaveAttribute("href", "/app/studio/demo-2");
  });

  it("恢复失败时保留这一行并说明原因", async () => {
    vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockRejectedValue(new Error("磁盘已满"));
    renderPanel();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "恢复「Old」" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("「Old」恢复失败：磁盘已满");
    expect(screen.getByRole("button", { name: "恢复「Old」" })).toBeEnabled();
  });

  it("切页后仍能收到每次恢复的结果，点击通知才进入恢复后的项目，不再刷新旧列表", async () => {
    useAppStore.setState({ workspaceNotifications: [], toast: null });
    const list = vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo, other], retention_days: 30 });
    const first = createDeferred<{ name: string }>();
    const second = createDeferred<{ name: string }>();
    vi.spyOn(API, "restoreDeletedProject").mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const { location } = renderPanel();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "恢复「Old」" }));
    await user.click(screen.getByRole("button", { name: "恢复「Other」" }));
    act(() => location.navigate("/app/studio"));
    await act(async () => {
      first.resolve({ name: "demo-2" });
      second.reject(new Error("磁盘已满"));
    });

    const notes = useAppStore.getState().workspaceNotifications;
    expect(notes).toEqual(expect.arrayContaining([
      expect.objectContaining({ tone: "success", text: "原名已被占用，「Old」已恢复为 demo-2" }),
      expect.objectContaining({ tone: "error", text: "「Other」恢复失败：磁盘已满" }),
    ]));
    expect(location.history.at(-1)).toBe("/app/studio");
    expect(list).toHaveBeenCalledOnce();
    act(() => notes.find((note) => note.tone === "success")?.action?.onClick());
    expect(location.history.at(-1)).toBe("/app/studio/demo-2");
  });

  it.each(["原地", "离页", "返回"])("彻底删除失败（%s）只在当前可见位置提示一次，不自动重试", async (where) => {
    useAppStore.setState({ workspaceNotifications: [], toast: null });
    vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo], retention_days: 30 });
    const pending = createDeferred<{ success: boolean }>();
    const purge = vi.spyOn(API, "purgeDeletedProject").mockReturnValue(pending.promise);
    const { location } = renderPanel();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "彻底删除「Old」" }));
    await user.click(await screen.findByRole("button", { name: "彻底删除项目" }));
    if (where !== "原地") act(() => location.navigate("/app/studio"));
    if (where === "返回") act(() => location.navigate("/app/settings"));
    await act(async () => pending.reject(new Error("服务暂不可用")));

    const notes = useAppStore.getState().workspaceNotifications;
    expect(notes).toHaveLength(where === "离页" ? 1 : 0);
    const message = where === "离页" ? notes[0].text : (await screen.findByRole("alert")).textContent;
    expect(message).toMatch(/Old.*服务暂不可用/);
    if (where === "离页") act(() => notes[0].action?.onClick());
    expect(location.history.at(-1)).toBe(where === "离页" ? "/app/settings?section=general&focus=deleted-projects" : "/app/settings");
    const name = where === "原地" ? "彻底删除项目" : "恢复「Old」";
    expect(await screen.findByRole("button", { name })).toBeEnabled();
    expect(purge).toHaveBeenCalledOnce();
  });

  it("彻底删除中返回时只锁住对应记录，成功后不再显示该行", async () => {
    const sibling = { ...other, name: deletedDemo.name };
    const list = vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo, sibling], retention_days: 30 });
    const pending = createDeferred<{ success: boolean }>();
    vi.spyOn(API, "purgeDeletedProject").mockReturnValue(pending.promise);
    const { location } = renderPanel();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "彻底删除「Old」" }));
    await user.click(await screen.findByRole("button", { name: "彻底删除项目" }));
    act(() => location.navigate("/app/studio"));
    act(() => location.navigate("/app/settings"));
    expect.soft(await screen.findByRole("button", { name: "恢复「Old」" })).toBeDisabled();
    expect.soft(screen.getByRole("button", { name: "彻底删除「Old」" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "恢复「Other」" })).toBeEnabled();
    list.mockResolvedValue({ projects: [sibling], retention_days: 30 });
    await act(async () => pending.resolve({ success: true }));
    expect(screen.queryByRole("button", { name: "恢复「Old」" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "恢复「Other」" })).toBeEnabled();
  });

  it("彻底删除需要二次确认，取消后不删除", async () => {
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "purgeDeletedProject").mockResolvedValue({ success: true });
    renderPanel();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "彻底删除「Old」" }));
    await user.click(within(await screen.findByRole("alertdialog", { name: "彻底删除「Old」？" })).getByRole("button", { name: "取消" }));
    expect(API.purgeDeletedProject).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "彻底删除「Old」" }));
    const confirm = await screen.findByRole("alertdialog", { name: "彻底删除「Old」？" });
    await user.click(within(confirm).getByRole("button", { name: "彻底删除项目" }));

    expect(API.purgeDeletedProject).toHaveBeenCalledWith("demo#deleted-20261020T080000Z");
    expect(await screen.findByText("没有已删除项目")).toBeInTheDocument();
  });
});
