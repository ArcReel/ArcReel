import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API } from "@/api";
import { studioProjectPath } from "@/components/studio/studio-location";
import { DeletedProjectsPanel } from "./DeletedProjectsPanel";

const deletedDemo = {
  id: "demo#deleted-20261020T080000Z",
  name: "demo",
  title: "Old",
  deleted_at: "2026-10-20T08:00:00+00:00",
  expires_at: "2026-11-19T08:00:00+00:00",
  size: 3 * 1024 * 1024,
};

function renderPanel(onRestored = vi.fn()) {
  const location = memoryLocation({ path: "/app/settings", record: true });
  render(
    <Router hook={location.hook}>
      <DeletedProjectsPanel openHref={studioProjectPath} onRestored={onRestored} />
    </Router>,
  );
  return { location, onRestored };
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
    const { onRestored } = renderPanel();
    const user = userEvent.setup();

    expect(await screen.findByText(/占用 3\.0 MB$/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复「Old」" }));

    expect(API.restoreDeletedProject).toHaveBeenCalledWith("demo#deleted-20261020T080000Z");
    const result = await screen.findByRole("status");
    expect(result).toHaveTextContent("原名已被占用，「Old」已恢复为 demo-2");
    expect(within(result).getByRole("link", { name: "打开 demo-2" })).toHaveAttribute("href", "/app/studio/demo-2");
    expect(await screen.findByText("没有已删除项目")).toBeInTheDocument();
    expect(onRestored).toHaveBeenCalledTimes(1);
  });

  it("恢复失败时保留这一行并说明原因", async () => {
    vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockRejectedValue(new Error("磁盘已满"));
    const { onRestored } = renderPanel();
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "恢复「Old」" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("「Old」恢复失败：磁盘已满");
    expect(screen.getByRole("button", { name: "恢复「Old」" })).toBeEnabled();
    expect(onRestored).not.toHaveBeenCalled();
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
