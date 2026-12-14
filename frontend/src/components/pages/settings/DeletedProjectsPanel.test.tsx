import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, ApiRequestError } from "@/api";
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
      .mockRejectedValueOnce(new Error("暂时不可用"))
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockResolvedValue({ name: "demo-2" });
    renderPanel();
    const user = userEvent.setup();

    expect(await screen.findByText(/占用 3\.0 MB$/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复「Old」" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("demo-2");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(API.restoreDeletedProject).toHaveBeenCalledExactlyOnceWith("demo#deleted-20261020T080000Z");
    const result = await screen.findByRole("status");
    expect(result).toHaveTextContent("原名已被占用，「Old」已恢复为 demo-2");
    expect(within(result).getByRole("link", { name: "打开 demo-2" })).toHaveAttribute("href", "/app/studio/demo-2");
    expect(await screen.findByText("没有已删除项目")).toBeInTheDocument();
  });

  it("另一条恢复的回读成功后，同时开放先前刷新失败的项目", async () => {
    const second = createDeferred<{ name: string }>();
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo, other], retention_days: 30 })
      .mockRejectedValueOnce(new Error("暂时不可用"))
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockReturnValueOnce(second.promise).mockResolvedValueOnce({ name: "demo-2" });
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: "恢复「Other」" }));
    await userEvent.click(screen.getByRole("button", { name: "恢复「Old」" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("demo-2");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();

    await act(async () => second.resolve({ name: "other" }));
    expect(screen.getByRole("link", { name: "打开 other" })).toBeVisible();
    expect(screen.getByRole("link", { name: "打开 demo-2" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("恢复回执丢失后仅回读，记录消失也不能据此打开同名项目", async () => {
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    const restore = vi.spyOn(API, "restoreDeletedProject").mockRejectedValue(new TypeError("Failed to fetch"));
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: "恢复「Old」" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("核对");
    expect(await screen.findByText("没有已删除项目")).toBeVisible();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(restore).toHaveBeenCalledOnce();
  });

  it("恢复失败时保留这一行并说明原因", async () => {
    vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockRejectedValue(new ApiRequestError("磁盘已满", undefined, 409));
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
      second.reject(new ApiRequestError("磁盘已满", undefined, 409));
    });

    const app = useAppStore.getState();
    app.pushNotification("项目内消息");
    app.clearWorkspaceNotifications();
    const notes = useAppStore.getState().workspaceNotifications;
    expect(notes).toHaveLength(2);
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

  it("彻底删除需要二次确认，取消不删除，失败后取消再开不残留错误", async () => {
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "purgeDeletedProject").mockRejectedValueOnce(new Error("暂不可用")).mockResolvedValue({ success: true });
    renderPanel();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "彻底删除「Old」" }));
    await user.click(within(await screen.findByRole("alertdialog", { name: "彻底删除「Old」？" })).getByRole("button", { name: "取消" }));
    expect(API.purgeDeletedProject).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "彻底删除「Old」" }));
    const confirm = await screen.findByRole("alertdialog", { name: "彻底删除「Old」？" });
    await user.click(within(confirm).getByRole("button", { name: "彻底删除项目" }));

    expect(await within(confirm).findByRole("alert")).toHaveTextContent("暂不可用");
    await user.click(within(confirm).getByRole("button", { name: "取消" }));
    await user.click(screen.getByRole("button", { name: "彻底删除「Old」" }));
    const retry = within(await screen.findByRole("alertdialog"));
    expect(retry.queryByRole("alert")).not.toBeInTheDocument();
    await user.click(retry.getByRole("button", { name: "彻底删除项目" }));
    expect(API.purgeDeletedProject).toHaveBeenLastCalledWith("demo#deleted-20261020T080000Z");
    expect(await screen.findByText("没有已删除项目")).toBeInTheDocument();
  });
});
