import * as viewport from "@/hooks/useIsMobile";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, onTestFinished, vi } from "vitest";

import { useAppStore, type Toast } from "@/stores/app-store";
import type { FileViewEntry, RestoredFile, RestoreResult, TrashRecord } from "@/types";

import { FileView } from "./FileView";

afterEach(() => vi.unstubAllGlobals());

function restoreResult(
  object: TrashRecord["object"], restored: RestoredFile[], download_only: string[] = [], degraded = false,
): RestoreResult {
  return { object, restored, degraded, download_only };
}

function requestUrl(input: RequestInfo | URL): string {
  return typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
}

it("previews a file in a mobile sheet and returns to the expanded directory", async () => {
  const mobile = vi.spyOn(viewport, "useIsMobile").mockReturnValue(true);
  onTestFinished(() => mobile.mockRestore());
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
    const path = new URL(requestUrl(input), "http://localhost").searchParams.get("path");
    if (path === "constructor/notes.txt") return new Response("场景说明");
    const entry = path
      ? { name: "notes.txt", path: "constructor/notes.txt", type: "file" }
      : { name: "constructor", path: "constructor", type: "directory" };
    return Response.json({ path, entries: [{ ...entry, size: 10, modified_at: "2026-01-01T00:00:00Z" }] });
  });
  const user = userEvent.setup();
  render(<FileView projectName="demo" openOwner={() => null} />);
  await user.click(await screen.findByRole("button", { name: /constructor/ }));
  await user.click(await screen.findByRole("button", { name: /notes.txt/ }));
  const sheet = await screen.findByRole("dialog", { name: "notes.txt" });
  expect(await within(sheet).findByText("场景说明")).toBeVisible();
  await user.click(within(sheet).getByRole("button", { name: "关闭" }));
  expect(await screen.findByRole("button", { name: /constructor/ })).toHaveAttribute("aria-expanded", "true");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("deletes checked files individually, retains a failed selection and restores one record", async () => {
  const entry = (name: string, role: FileViewEntry["role"] = "unreferenced"): FileViewEntry => ({
    name, path: name, type: "file", size: 10, modified_at: "2026-01-01T00:00:00Z", role,
  });
  const files = new Map([
    ...["a.txt", "b.txt", "c.txt"].map((name) => [name, entry(name)] as const),
    ["AGENTS.md", entry("AGENTS.md", "agent_config")] as const,
    [".agents", { ...entry(".agents"), type: "directory" }] as const,
    ["project.json", entry("project.json", "structure")] as const,
    ["source.txt", { ...entry("source.txt"), owner: { kind: "source" as const } }] as const,
  ]);
  const deleted: string[] = [];
  const restored: string[] = [];
  const toasts: Toast[] = [];
  onTestFinished(useAppStore.subscribe((state, previous) => {
    if (state.toast && state.toast !== previous.toast) toasts.push(state.toast);
  }));
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(requestUrl(input), "http://localhost");
    const path = url.searchParams.get("path") ?? "";
    if (init?.method === "DELETE") {
      deleted.push(path);
      if (path === "b.txt") return Response.json({ detail: "file is now referenced" }, { status: 409 });
      files.delete(path);
      return Response.json({ record: { id: `record-${path}` } });
    }
    if (init?.method === "POST") {
      restored.push(url.pathname);
      files.set("c.txt", entry("c.txt"));
      return Response.json(restoreResult({ kind: "file", path: "c.txt" }, [{ original: "c.txt", path: "c.txt", as_history: false }]));
    }
    return Response.json({ path: "", entries: [...files.values()] });
  });
  render(<FileView projectName="demo" openOwner={() => null} />);
  const user = userEvent.setup();
  for (const name of ["a.txt", "b.txt", "c.txt"]) {
    await user.click(await screen.findByRole("checkbox", { name: `选择 ${name}` }));
  }
  expect(screen.queryByRole("button", { name: /AGENTS.md/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "系统文件" }));
  expect(screen.getByRole("button", { name: /AGENTS.md/ })).toBeVisible();
  expect(screen.getByRole("button", { name: /\.agents/ })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("checkbox", { name: "选择 project.json" })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: "选择 source.txt" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "移入项目回收站（3）" }));

  await waitFor(() => expect(screen.getByRole("button", { name: "移入项目回收站（1）" })).toBeEnabled());
  expect(deleted).toEqual(["a.txt", "b.txt", "c.txt"]);
  expect(screen.getByRole("checkbox", { name: "选择 b.txt" })).toBeChecked();
  await waitFor(() => expect(screen.queryByRole("checkbox", { name: "选择 c.txt" })).not.toBeInTheDocument());
  expect(toasts.some((toast) => toast.text.includes("b.txt") && toast.tone === "error")).toBe(true);
  const action = toasts.find((toast) => toast.text.startsWith("c.txt "))?.action;
  expect(action?.label).toBe("恢复");
  act(() => action?.onClick());
  await screen.findByRole("checkbox", { name: "选择 c.txt" });
  expect(restored).toEqual(["/api/v1/projects/demo/trash/record-c.txt/restore"]);
  expect(files.has("a.txt")).toBe(false);

  await user.click(screen.getByRole("checkbox", { name: "选择 c.txt" }));
  files.set("b.txt", entry("b.txt", "referenced"));
  files.delete("c.txt");
  await user.click(screen.getByRole("button", { name: "刷新" }));
  await waitFor(() => expect(screen.queryByRole("checkbox", { name: "选择 b.txt" })).not.toBeInTheDocument());
  expect(screen.queryByRole("button", { name: /移入项目回收站（/ })).not.toBeInTheDocument();
});

it("ignores an older directory response after refresh has taken over", async () => {
  let finishOld!: (response: Response) => void;
  let oldSignal: AbortSignal | null | undefined;
  let calls = 0;
  vi.stubGlobal("fetch", (_input: RequestInfo | URL, init?: RequestInit) => {
    calls++;
    if (calls === 1) {
      oldSignal = init?.signal;
      return new Promise<Response>((resolve) => { finishOld = resolve; });
    }
    return Promise.resolve(Response.json({ path: "", entries: [] }));
  });
  render(<FileView projectName="demo" openOwner={() => null} />);
  await userEvent.setup().click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByText("空目录");
  expect(oldSignal?.aborted).toBe(true);

  await act(async () => {
    finishOld(Response.json({
      path: "", entries: [{ name: "old.txt", path: "old.txt", type: "file", role: "unreferenced", size: 1 }],
    }));
  });

  expect(screen.queryByRole("button", { name: /old\.txt/ })).not.toBeInTheDocument();
});

const record = (id: string) => ({
  id, object: { kind: "file", path: `${id}.txt` }, files: [`${id}.txt`], schema_version: 1,
  deleted_at: "2026-01-01T00:00:00Z", origin: "user", size: 1, has_snapshot: false, download_only: false,
});

it("prevents another purge while the confirmation is closing", async () => {
  const purge = vi.fn();
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "DELETE") {
      purge();
      return Response.json({ purged: 1 });
    }
    if (requestUrl(input).endsWith("/trash")) {
      return Response.json({ records: [record("a")], total_size: 1, retention_days: 30 });
    }
    return Response.json({ path: "", entries: [] });
  });
  render(<FileView projectName="demo" openOwner={() => null} />);
  fireEvent.click(screen.getByRole("tab", { name: "项目回收站" }));
  fireEvent.click(await screen.findByRole("button", { name: "清空项目回收站" }));
  const dialog = screen.getByRole("alertdialog");
  dialog.getAnimations = () => [];
  const confirm = within(dialog).getByRole("button", { name: "清空项目回收站" });
  await act(async () => { fireEvent.click(confirm); });
  expect(dialog).toHaveAttribute("inert");
  expect(confirm).toBeDisabled();
  fireEvent.click(confirm);
  expect(purge).toHaveBeenCalledTimes(1);
});

it("keeps each in-flight restore protected until its own request finishes", async () => {
  const pending = new Map<string, () => void>();
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(requestUrl(input), "http://localhost");
    if (init?.method === "POST") {
      const id = url.pathname.split("/").at(-2) ?? "";
      return new Promise<Response>((resolve) => {
        pending.set(id, () => resolve(Response.json(restoreResult({ kind: "file", path: `${id}.txt` }, [{ original: `${id}.txt`, path: `${id}.txt`, as_history: false }]))));
      });
    }
    if (url.pathname.endsWith("/trash")) {
      return Promise.resolve(Response.json({ records: [record("a"), record("b")], total_size: 2, retention_days: 30 }));
    }
    return Promise.resolve(Response.json({ path: "", entries: [] }));
  });
  render(<FileView projectName="demo" openOwner={() => null} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("tab", { name: "项目回收站" }));
  const [restoreA, restoreB] = await screen.findAllByRole("button", { name: "恢复" });
  await user.click(restoreA);
  await user.click(restoreB);
  await waitFor(() => expect(pending.size).toBe(2));
  expect(screen.getByRole("button", { name: "清空项目回收站" })).toBeDisabled();

  await act(async () => pending.get("b")?.());

  await waitFor(() => expect(screen.getAllByRole("button", { name: "恢复" })[1]).toBeEnabled());
  expect(screen.getAllByRole("button", { name: "恢复" })[0]).toBeDisabled();
  expect(screen.getByRole("button", { name: "清空项目回收站" })).toBeDisabled();

  await act(async () => pending.get("a")?.());
  await waitFor(() => expect(screen.getByRole("button", { name: "清空项目回收站" })).toBeEnabled());
});
