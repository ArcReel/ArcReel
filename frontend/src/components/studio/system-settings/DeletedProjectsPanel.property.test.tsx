import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import * as fc from "fast-check";
import { expect, it, vi } from "vitest";
import { Route, Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, ApiRequestError } from "@/api";
import { studioProjectPath } from "@/components/studio/studio-location";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { createDeferred } from "@/test/deferred";
import { propertyParameters, propertyTimeout } from "@/test/property";
import { DeletedProjectsPanel } from "./DeletedProjectsPanel";

const file = "src/components/studio/system-settings/DeletedProjectsPanel.property.test.tsx";
const operation = fc.constantFrom("恢复", "彻底删除");
const failure = fc.constantFrom("none", "previous", "current");
const button = (label: string) => screen.getByLabelText(label, { selector: "button" });

it("同一删除记录跨页互斥，旧登录的完成不能交付或解锁新操作", { timeout: propertyTimeout }, async ({ task }) => {
  await fc.assert(fc.asyncProperty(operation, operation, fc.boolean(), failure, async (old, current, away, failed) => {
    const record = { id: "demo#1", name: "demo", title: "甲", size: 20, deleted_at: "2026-10-20", expires_at: "2026-11-19" };
    const sibling = { ...record, id: "demo#2", title: "乙" };
    const list = vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [record, sibling], retention_days: 30 });
    const first = createDeferred<void>();
    const second = createDeferred<void>();
    const restore = vi.spyOn(API, "restoreDeletedProject");
    const purge = vi.spyOn(API, "purgeDeletedProject");
    const location = memoryLocation({ path: "/settings" });
    const visit = async (path: string) => act(async () => { location.navigate(path); });
    function submit(action: string, response: Promise<void>, name: string) {
      restore.mockImplementation(async () => { await response; return { name }; });
      purge.mockImplementation(async () => { await response; return { success: true }; });
      const trigger = button(action + "「甲」");
      expect(trigger).toBeEnabled();
      fireEvent.click(trigger);
      if (action === "彻底删除") fireEvent.click(screen.getByRole("button", { name: "彻底删除项目" }));
    }
    try {
      useAuthStore.getState().login("previous", "甲");
      await act(async () => {
        render(<Router hook={location.hook}><Route path="/settings"><DeletedProjectsPanel openHref={studioProjectPath} /></Route></Router>);
      });
      submit(old, first.promise, "demo-old");
      await visit("/login");
      useAppStore.getState().pushNotification("上次恢复", "success", { scope: "global" });
      useAuthStore.getState().logout();
      expect(useAppStore.getState().workspaceNotifications).toEqual([]);
      expect(useAppStore.getState().toast).toBeNull();
      useAuthStore.getState().login("current", "乙");
      await visit("/settings");
      submit(current, second.promise, "demo-2");
      await visit("/studio");
      if (!away) await visit("/settings");
      await act(async () => {
        if (failed === "previous") first.reject(new ApiRequestError("旧操作失败", undefined, 409));
        else first.resolve();
      });
      if (away) await visit("/settings");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByRole("link")).not.toBeInTheDocument();
      expect(useAppStore.getState().workspaceNotifications).toEqual([]);
      for (const action of ["恢复", "彻底删除"]) {
        const blocked = button(action + "「甲」");
        expect(blocked).toBeDisabled();
        fireEvent.click(blocked);
        expect(button(action + "「乙」")).toBeEnabled();
      }
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
      expect(restore.mock.calls.length + purge.mock.calls.length).toBe(2);
      if (failed === "current") {
        await act(async () => second.reject(new ApiRequestError("当前操作失败", undefined, 409)));
      } else {
        list.mockResolvedValue({ projects: [sibling], retention_days: 30 });
        await act(async () => second.resolve());
      }
      const remaining = screen.queryAllByLabelText(/「甲」/, { selector: "button" });
      expect(remaining).toHaveLength(failed === "current" ? 2 : 0);
      for (const action of remaining) expect(action).toBeEnabled();
      expect(button("恢复「乙」")).toBeEnabled();
      const links = screen.queryAllByRole("link").map((link) => link.getAttribute("href"));
      expect(links).toEqual(current === "恢复" && failed !== "current" ? ["/app/studio/demo-2"] : []);
    } finally {
      cleanup();
      useAuthStore.getState().logout();
      useAuthStore.setState(useAuthStore.getInitialState(), true);
      useAppStore.setState(useAppStore.getInitialState(), true);
      vi.restoreAllMocks();
    }
  }), propertyParameters(file, task.name));
});
