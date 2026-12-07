import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { API, ApiRequestError } from "@/api";
import { createDeferred } from "@/test/deferred";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useProjectsStore } from "@/stores/projects-store";
import { ProjectsPage } from "@/components/pages/ProjectsPage";
import type { ImportFailureDiagnostics, ProjectSummary } from "@/types";
import type { WorkflowMigrationReport } from "@/types/workflow";

const UPGRADE_REPORT: WorkflowMigrationReport = {
  schema_version: 2,
  migrated_at: "2026-10-13T00:00:00Z",
  from_schema_version: 14,
  to_schema_version: 18,
  complete: true,
  registered: {},
  adjusted: [
    {
      code: "script_binding_canonicalized",
      episode: 3,
      file: "scripts/episode_3.json",
      backup: null,
      params: { from: "scripts/custom.json", to: "scripts/episode_3.json" },
    },
  ],
  skipped: [],
  acknowledged_at: null,
};

vi.mock("@/components/pages/CreateProjectModal", () => ({
  CreateProjectModal: () => <div data-testid="create-project-modal">Create Project Modal</div>,
}));

const DAY_MS = 24 * 60 * 60 * 1000;

interface SummaryOptions {
  title?: string;
  episodes?: { total: number; completed?: number; inProduction?: number };
  needsRepair?: boolean;
  repairReason?: string;
  sourceRemaining?: boolean;
  lastActivityAt?: string | null;
}

function summary(name: string, options: SummaryOptions = {}): ProjectSummary {
  const { total = 0, completed = 0, inProduction = 0 } = options.episodes ?? { total: 0 };
  return {
    name,
    title: options.title ?? name,
    style: "Anime",
    thumbnail: null,
    last_activity_at: options.lastActivityAt ?? null,
    status: {
      needs_repair: options.needsRepair ?? false,
      repair_reason: options.repairReason ?? null,
      assets: {
        character: { total: 0, available: 0, stale: 0 },
        scene: { total: 0, available: 0, stale: 0 },
        prop: { total: 0, available: 0, stale: 0 },
      },
      episodes_summary: { total, scripted: total, in_production: inProduction, completed },
      source_remaining: options.sourceRemaining ?? false,
    },
  };
}

function importResult(projectName: string, diagnostics: { auto_fixed: never[] | { code: string; message: string }[]; warnings: { code: string; message: string }[] }) {
  return {
    success: true,
    project_name: projectName,
    project: {
      title: "Imported Demo",
      content_mode: "narration",
      style: "Anime",
      episodes: [],
      characters: {},
      scenes: {},
      props: {},
    },
    warnings: [],
    conflict_resolution: "none",
    diagnostics,
  } as Awaited<ReturnType<typeof API.importProject>>;
}

function importError(
  message: string,
  extra: {
    status?: number;
    conflict_project_name?: string;
    confirmation_required?: boolean;
    migration_report?: WorkflowMigrationReport;
    migration_report_episodes?: { episode: number; title: string }[];
    diagnostics?: ImportFailureDiagnostics;
  } = {},
) {
  return Object.assign(new Error(message), extra);
}

function renderPage() {
  const location = memoryLocation({ path: "/app/projects", record: true });
  return {
    ...render(
      <Router hook={location.hook}>
        <ProjectsPage />
      </Router>,
    ),
    location,
  };
}

function chooseZip(container: HTMLElement, name = "project.zip") {
  const file = new File(["zip"], name, { type: "application/zip" });
  fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, { target: { files: [file] } });
  return file;
}

async function projectList() {
  return screen.findByRole("list", { name: "项目" });
}

async function openCardMenu(title: string) {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: `「${title}」的更多操作` }));
  return user;
}

describe("ProjectsPage", () => {
  beforeEach(() => {
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useAppStore.setState(useAppStore.getInitialState(), true);
    useConfigStatusStore.setState(useConfigStatusStore.getInitialState(), true);
    vi.restoreAllMocks();
  });

  it("shows a loading status while projects are being fetched", () => {
    vi.spyOn(API, "listProjects").mockImplementation(() => new Promise(() => {}));

    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("加载项目列表…");
  });

  it("explains a failed load instead of showing an empty lobby", async () => {
    vi.spyOn(API, "listProjects").mockRejectedValue(new Error("network down"));

    renderPage();
    await waitFor(() => {
      expect(useAppStore.getState().toast?.text).toBe("项目列表加载失败：network down");
    });
  });

  it("invites creating or importing the first project when there are none", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });

    renderPage();

    expect(await screen.findByText("还没有项目")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/^项目$/);
    expect(screen.getByRole("button", { name: "导入 ZIP" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "新建项目" })).toHaveLength(2);
    expect(screen.queryByRole("list", { name: "项目" })).not.toBeInTheDocument();
  });

  it("opens the create wizard from the header's primary button", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("demo")] });

    renderPage();
    await projectList();
    const [create] = screen.getAllByRole("button", { name: "新建项目" });
    expect(screen.getAllByRole("button", { name: "新建项目" })).toHaveLength(1);
    fireEvent.click(create);

    expect(await screen.findByTestId("create-project-modal")).toBeInTheDocument();
  });

  it("opens the zip picker from the header's import button", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("demo")] });
    const pick = vi.spyOn(HTMLInputElement.prototype, "click").mockImplementation(() => {});

    renderPage();
    await projectList();
    fireEvent.click(screen.getByRole("button", { name: "导入 ZIP…" }));

    expect(pick).toHaveBeenCalled();
  });

  it("links to external agent access from the header", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    renderPage();

    expect(await screen.findByRole("link", { name: "外部 Agent 接入" })).toHaveAttribute(
      "href",
      "/app/settings?section=external-agent",
    );
  });

  it("does not mark settings incomplete when only the embedded agent’s upstream API key is missing", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [{
        id: "gemini",
        display_name: "Google Gemini",
        description: "Google Gemini API",
        status: "ready",
        media_types: ["image", "video", "text"],
        capabilities: [],
        credential_count: 1,
        models: {},
      }],
    });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      settings: { anthropic_api_key: { is_set: false, masked: null } },
    } as never);

    await useConfigStatusStore.getState().fetch();
    expect(useConfigStatusStore.getState().isComplete).toBe(true);

    renderPage();

    await screen.findByText("还没有项目");
    expect(screen.queryByLabelText("配置不完整")).not.toBeInTheDocument();
  });

  it("reports each card's episode progress and when it was last worked on", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({
      projects: [
        summary("halfway", {
          title: "Halfway",
          episodes: { total: 4, completed: 1, inProduction: 1 },
          lastActivityAt: new Date(Date.now() - 3 * DAY_MS).toISOString(),
        }),
        summary("done", { title: "Done", episodes: { total: 3, completed: 3 } }),
        summary("fresh", { title: "Fresh", lastActivityAt: new Date().toISOString() }),
      ],
    });

    renderPage();
    const list = await projectList();

    const halfway = within(list).getByRole("link", { name: /Halfway/ });
    expect(halfway).toHaveAttribute("href", "/app/projects/halfway");
    expect(halfway).toHaveTextContent("制作中");
    expect(halfway).toHaveTextContent("已完成 1 / 4 集 · 3天前更新");

    const done = within(list).getByRole("link", { name: /Done/ });
    expect(done).toHaveTextContent("已完成");
    expect(done).toHaveTextContent(/^.*3 集$/);

    const fresh = within(list).getByRole("link", { name: /Fresh/ });
    expect(fresh).toHaveTextContent("尚未建集");
    expect(fresh).toHaveTextContent("刚刚更新");
  });

  it("explains a project that needs repair in plain words, folds the raw failure, and retries the upgrade from the card", async () => {
    const broken = summary("broken", {
      title: "Broken",
      episodes: { total: 2 },
      needsRepair: true,
      repairReason: "versions/versions.json: invalid version history",
    });
    const listProjects = vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [broken] });
    const retry = vi.spyOn(API, "retryProjectMigration").mockResolvedValue({ success: true });

    renderPage();
    const item = within(await projectList()).getByRole("listitem");
    const link = within(item).getByRole("link", { name: /Broken/ });

    expect(link).toHaveTextContent("待修复");
    expect(within(item).getByText(/项目数据升级没有完成，暂时不能生成/)).toBeVisible();
    expect(within(item).queryByText("versions/versions.json: invalid version history")).not.toBeInTheDocument();
    fireEvent.click(within(item).getByRole("button", { name: "技术详情" }));
    expect(within(item).getByText("versions/versions.json: invalid version history")).toBeVisible();

    listProjects.mockResolvedValue({ projects: [summary("broken", { title: "Broken", episodes: { total: 2 } })] });
    fireEvent.click(within(item).getByRole("button", { name: "重试升级" }));
    await waitFor(() => expect(retry).toHaveBeenCalledWith("broken"));
    await waitFor(() => expect(within(item).queryByRole("button", { name: "重试升级" })).not.toBeInTheDocument());
  });

  it("keeps the repair card and reports only the refresh error after a successful retry", async () => {
    vi.spyOn(API, "listProjects")
      .mockResolvedValueOnce({ projects: [summary("broken", { needsRepair: true })] })
      .mockRejectedValueOnce(new Error("network down"));
    vi.spyOn(API, "retryProjectMigration").mockResolvedValue({ success: true });
    const pushToast = vi.spyOn(useAppStore.getState(), "pushToast");
    renderPage();

    const card = within(await projectList()).getByRole("listitem");
    await userEvent.click(within(card).getByRole("button", { name: "重试升级" }));

    await waitFor(() => expect(useAppStore.getState().toast?.text).toBe("项目列表加载失败：network down"));
    expect(pushToast).not.toHaveBeenCalledWith("数据升级已完成，生成功能已恢复。", "success");
    expect(within(card).getByRole("button", { name: "重试升级" })).toBeEnabled();
  });

  it("shows the latest migration diagnosis while refreshing, then follows the list's reason", async () => {
    const broken = summary("broken", { needsRepair: true, repairReason: "old diagnosis" });
    const refresh = createDeferred<Awaited<ReturnType<typeof API.listProjects>>>();
    const list = vi.spyOn(API, "listProjects").mockResolvedValueOnce({ projects: [broken] }).mockReturnValueOnce(refresh.promise);
    vi.spyOn(API, "retryProjectMigration").mockRejectedValue(new ApiRequestError("升级失败", { reason: "new diagnosis" }, 422));
    renderPage();

    const card = within(within(await projectList()).getByRole("listitem"));
    fireEvent.click(card.getByRole("button", { name: "技术详情" }));
    fireEvent.click(card.getByRole("button", { name: "重试升级" }));
    expect(await card.findByText("new diagnosis")).toBeVisible();
    expect(list).toHaveBeenCalledTimes(2);
    expect(card.queryByText("old diagnosis")).not.toBeInTheDocument();

    refresh.resolve({ projects: [summary("broken", { needsRepair: true, repairReason: "persisted diagnosis" })] });
    expect(await card.findByText("persisted diagnosis")).toBeVisible();
    expect(card.getByRole("button", { name: "重试升级" })).toBeEnabled();
  });

  it("disables every item in an already open card menu while that project's migration runs", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("A", { needsRepair: true })] });
    const migration = createDeferred<{ success: boolean }>();
    vi.spyOn(API, "retryProjectMigration").mockReturnValue(migration.promise);
    renderPage();

    const retry = await screen.findByRole("button", { name: "重试升级" });
    await openCardMenu("A");
    const menu = within(await screen.findByRole("menu"));
    fireEvent.click(retry);
    for (const name of ["重命名", "导出", "删除"]) {
      const item = menu.getByRole("menuitem", { name });
      expect(item).toHaveAttribute("aria-disabled", "true");
      fireEvent.click(item);
    }
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    await act(async () => migration.resolve({ success: true }));
  });

  it("closes the pending export choice if a migration starts on the same project", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("A", { needsRepair: true })] });
    const migration = createDeferred<{ success: boolean }>();
    vi.spyOn(API, "retryProjectMigration").mockReturnValue(migration.promise);
    const exportToken = vi.spyOn(API, "requestExportToken");
    renderPage();

    const retry = await screen.findByRole("button", { name: "重试升级" });
    const user = await openCardMenu("A");
    await user.click(await screen.findByRole("menuitem", { name: "导出" }));
    expect(await screen.findByRole("dialog", { name: "选择导出范围" })).toBeVisible();
    fireEvent.click(retry);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "选择导出范围" })).not.toBeInTheDocument());
    expect(exportToken).not.toHaveBeenCalled();
    await act(async () => migration.resolve({ success: true }));
  });

  it("retries a failed cover at the same URL after a successful list refresh", async () => {
    const project = { ...summary("broken", { needsRepair: true }), thumbnail: "/covers/demo.png" };
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [project] });
    vi.spyOn(API, "retryProjectMigration").mockResolvedValue({ success: true });
    renderPage();

    const card = within(within(await projectList()).getByRole("listitem"));
    fireEvent.error(card.getByRole("presentation"));
    expect(card.queryByRole("presentation")).not.toBeInTheDocument();
    fireEvent.click(card.getByRole("button", { name: "重试升级" }));
    expect(await card.findByRole("presentation")).toHaveAttribute("src", "/covers/demo.png");
  });

  it.each([
    { action: "重命名", role: "dialog", submitLabel: "保存" },
    { action: "删除", role: "alertdialog", submitLabel: "删除项目" },
  ])("guards an open $action dialog and sibling actions during migration retry", async ({ action, role, submitLabel }) => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("A", { needsRepair: true }), summary("B")] });
    const migration = createDeferred<{ success: boolean }>();
    const retry = vi.spyOn(API, "retryProjectMigration").mockReturnValue(migration.promise);
    const rename = vi.spyOn(API, "updateProject");
    const remove = vi.spyOn(API, "deleteProject");
    renderPage();

    const retryButton = await screen.findByRole("button", { name: "重试升级" });
    const menu = screen.getByRole("button", { name: "「A」的更多操作" });
    const otherMenu = screen.getByRole("button", { name: "「B」的更多操作" });
    const user = await openCardMenu("A");
    await user.click(await screen.findByRole("menuitem", { name: action }));
    const dialog = within(await screen.findByRole(role));
    if (action === "重命名") await user.type(dialog.getByRole("textbox"), " edited");
    const submit = dialog.getByRole("button", { name: submitLabel });

    act(() => {
      retryButton.click();
      if (action === "重命名") fireEvent.submit(dialog.getByRole("textbox").closest("form")!);
      else submit.click();
    });
    expect(retry).toHaveBeenCalledTimes(1);
    expect(rename).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
    expect(submit).toBeDisabled();
    expect(menu).toBeDisabled();
    expect(otherMenu).toBeEnabled();

    await act(async () => migration.resolve({ success: true }));
    expect(menu).toBeEnabled();
    expect(submit).toBeEnabled();
  });

  it.each([
    { action: "重命名", role: "dialog", submitLabel: "保存", method: "updateProject" },
    { action: "删除", role: "alertdialog", submitLabel: "删除项目", method: "deleteProject" },
  ] as const)("blocks migration while $action is submitting and releases it after failure", async ({ action, role, submitLabel, method }) => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("A", { needsRepair: true })] });
    const pending = createDeferred<never>();
    vi.spyOn(API, method).mockReturnValue(pending.promise);
    const retry = vi.spyOn(API, "retryProjectMigration");
    renderPage();

    const retryButton = await screen.findByRole("button", { name: "重试升级" });
    const user = await openCardMenu("A");
    await user.click(await screen.findByRole("menuitem", { name: action }));
    const dialog = within(await screen.findByRole(role));
    if (action === "重命名") await user.type(dialog.getByRole("textbox"), " edited");
    await user.click(dialog.getByRole("button", { name: submitLabel }));
    expect(retryButton).toBeDisabled();
    fireEvent.click(retryButton);
    expect(retry).not.toHaveBeenCalled();

    await act(async () => pending.reject(new Error("write failed")));
    expect(dialog.getByRole("alert")).toHaveTextContent("write failed");
    expect(retryButton).toBeEnabled();
  });

  it("keeps a project's retry disabled while exporting even when another project starts and finishes exporting", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({
      projects: [
        summary("broken-a", { title: "Broken A", needsRepair: true, repairReason: "missing A" }),
        summary("broken-b", { title: "Broken B", needsRepair: true, repairReason: "missing B" }),
      ],
    });
    const exportA = createDeferred<Awaited<ReturnType<typeof API.requestExportToken>>>();
    const exportB = createDeferred<Awaited<ReturnType<typeof API.requestExportToken>>>();
    vi.spyOn(API, "requestExportToken").mockImplementation((name) =>
      name === "broken-a" ? exportA.promise : exportB.promise,
    );
    const retry = vi.spyOn(API, "retryProjectMigration");

    renderPage();
    const user = userEvent.setup();
    const list = await projectList();
    const cardA = within(list).getByRole("link", { name: /Broken A/ }).closest("article")!;
    const cardB = within(list).getByRole("link", { name: /Broken B/ }).closest("article")!;
    const retryA = within(cardA).getByRole("button", { name: "重试升级" });
    const retryB = within(cardB).getByRole("button", { name: "重试升级" });

    await user.click(within(cardA).getByRole("button", { name: "「Broken A」的更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "导出" }));
    await user.click(within(await screen.findByRole("dialog", { name: "选择导出范围" })).getByRole("button", { name: "导出" }));
    expect(retryA).toBeDisabled();
    expect(retryB).toBeEnabled();

    await user.click(within(cardB).getByRole("button", { name: "「Broken B」的更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "导出" }));
    await user.click(within(await screen.findByRole("dialog", { name: "选择导出范围" })).getByRole("button", { name: "导出" }));
    expect(retryA).toBeDisabled();
    expect(retryB).toBeDisabled();

    await act(async () => exportB.reject(new Error("export B failed")));
    expect(retryB).toBeEnabled();
    expect(retryA).toBeDisabled();
    fireEvent.click(retryA);
    expect(retry).not.toHaveBeenCalled();

    await act(async () => exportA.reject(new Error("export A failed")));
    expect(retryA).toBeEnabled();
  });

  it("reads every card one way: filter counts, status label, progress bar and episode line agree", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({
      projects: [
        summary("empty", { title: "Empty" }),
        summary("starting", { title: "Starting", episodes: { total: 1, inProduction: 1 } }),
        summary("broken", { title: "Broken", episodes: { total: 2, completed: 1 }, needsRepair: true, repairReason: "x" }),
        summary("done", { title: "Done", episodes: { total: 3, completed: 3 } }),
        summary("unplanned", { title: "Unplanned", episodes: { total: 10, completed: 10 }, sourceRemaining: true }),
      ],
    });

    renderPage();
    const list = await projectList();
    const card = (title: string) => within(list).getByRole("link", { name: new RegExp(title) });
    const progress = (title: string) =>
      (card(title).querySelector("[style*='--progress']") as HTMLElement | null)?.style.getPropertyValue("--progress") ?? null;

    expect(card("Empty")).toHaveTextContent("尚未建集");
    expect(progress("Empty")).toBeNull();
    expect(card("Starting")).toHaveTextContent("制作中");
    expect(card("Starting")).toHaveTextContent("已完成 0 / 1 集");
    expect(progress("Starting")).toBe("0%");
    expect(card("Broken")).toHaveTextContent("待修复");
    expect(progress("Broken")).toBeNull();
    expect(card("Done")).toHaveTextContent("已完成");
    expect(progress("Done")).toBe("100%");
    expect(card("Unplanned")).toHaveTextContent("制作中");
    expect(card("Unplanned")).toHaveTextContent("10 集已完成，尚有原文待分集");

    expect(screen.getByRole("button", { name: /^全部\s*5$/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^制作中\s*2$/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^尚未建集\s*1$/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^已完成\s*1$/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^待修复\s*1$/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^制作中\s*2$/ }));
    const shown = within(await projectList()).getAllByRole("link").map((link) => link.getAttribute("href"));
    expect(shown).toEqual(["/app/projects/starting", "/app/projects/unplanned"]);
  });

  it("keeps the server's most-recent-first order", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({
      projects: [summary("newest"), summary("older"), summary("oldest")],
    });

    renderPage();
    const hrefs = within(await projectList()).getAllByRole("link").map((link) => link.getAttribute("href"));
    expect(hrefs).toEqual(["/app/projects/newest", "/app/projects/older", "/app/projects/oldest"]);
  });

  it("searches titles and project IDs, and clears back to every project", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({
      projects: [summary("night-rain", { title: "夜雨" }), summary("harbor", { title: "港口" })],
    });

    renderPage();
    await projectList();
    const search = screen.getByRole("searchbox", { name: "搜索项目" });

    fireEvent.change(search, { target: { value: "harbor" } });
    expect(within(await projectList()).getAllByRole("link")).toHaveLength(1);

    fireEvent.change(search, { target: { value: "不存在" } });
    expect(await screen.findByText("没有匹配的项目")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(within(await projectList()).getAllByRole("link")).toHaveLength(2);
  });

  it("renames a project without changing its ID", async () => {
    vi.spyOn(API, "listProjects")
      .mockResolvedValueOnce({ projects: [summary("second", { title: "Second" })] })
      .mockResolvedValueOnce({ projects: [summary("second", { title: "Second Cut" })] });
    vi.spyOn(API, "updateProject").mockResolvedValue({ success: true } as never);

    renderPage();
    const user = await openCardMenu("Second");
    await user.click(await screen.findByRole("menuitem", { name: "重命名" }));
    const dialog = await screen.findByRole("dialog", { name: "重命名项目" });
    expect(dialog).toHaveTextContent("项目 ID「second」不随标题变化");

    const input = within(dialog).getByRole("textbox", { name: "项目标题" });
    await user.clear(input);
    await user.type(input, "  Second Cut  ");
    await user.click(within(dialog).getByRole("button", { name: "保存" }));

    expect(API.updateProject).toHaveBeenCalledWith("second", { title: "Second Cut" });
    const card = await within(await projectList()).findByRole("link", { name: /Second Cut/ });
    expect(card).toHaveAttribute("href", "/app/projects/second");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "重命名项目" })).not.toBeInTheDocument());
  });

  it("keeps the rename dialog open and shows why saving failed", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("second", { title: "Second" })] });
    vi.spyOn(API, "updateProject").mockRejectedValue(new Error("标题不能超过 100 字"));

    renderPage();
    const user = await openCardMenu("Second");
    await user.click(await screen.findByRole("menuitem", { name: "重命名" }));
    const dialog = await screen.findByRole("dialog", { name: "重命名项目" });
    await user.type(within(dialog).getByRole("textbox", { name: "项目标题" }), "!");
    await user.click(within(dialog).getByRole("button", { name: "保存" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("标题不能超过 100 字");
  });

  it("deletes a project only after confirming, then drops it from the grid", async () => {
    vi.spyOn(API, "listProjects")
      .mockResolvedValueOnce({ projects: [summary("first", { title: "First" }), summary("second", { title: "Second" })] })
      .mockResolvedValueOnce({ projects: [summary("first", { title: "First" })] });
    vi.spyOn(API, "deleteProject").mockResolvedValue({ success: true } as never);

    renderPage();
    const user = await openCardMenu("Second");
    await user.click(await screen.findByRole("menuitem", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog", { name: "删除「Second」？" });
    expect(API.deleteProject).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole("button", { name: "删除项目" }));

    expect(API.deleteProject).toHaveBeenCalledWith("second");
    await waitFor(() => {
      expect(screen.queryByRole("link", { name: /Second/ })).not.toBeInTheDocument();
    });
  });

  it("keeps the delete confirmation open and shows the backend's reason when deleting fails", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("second", { title: "Second" })] });
    vi.spyOn(API, "deleteProject").mockRejectedValue(new Error("项目名称 'second' 非法"));

    renderPage();
    const user = await openCardMenu("Second");
    await user.click(await screen.findByRole("menuitem", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog", { name: "删除「Second」？" });
    await user.click(within(dialog).getByRole("button", { name: "删除项目" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("项目名称 'second' 非法");
  });

  const deletedDemo = {
    id: "demo#deleted-20261020T080000Z",
    name: "demo",
    title: "Old",
    deleted_at: "2026-10-20T08:00:00+00:00",
    expires_at: "2026-11-19T08:00:00+00:00",
    size: 3 * 1024 * 1024,
  };

  it("shows how much space each deleted project takes", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "listDeletedProjects").mockResolvedValue({ projects: [deletedDemo], retention_days: 30 });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "已删除项目" }));
    const dialog = await screen.findByRole("dialog", { name: "已删除项目" });

    expect(await within(dialog).findByText(/占用 3\.0 MB$/)).toBeInTheDocument();
  });

  it("reloads deleted projects after a restore cancels the reopened dialog's in-flight listing", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    const deletedMeanwhile = { ...deletedDemo, id: "other#deleted-20261021T080000Z", name: "other", title: "Other" };
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValue({ projects: [deletedMeanwhile], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockResolvedValue({ name: "demo" });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "已删除项目" }));
    const first = await screen.findByRole("dialog", { name: "已删除项目" });
    await within(first).findByRole("button", { name: "恢复「Old」" });
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "已删除项目" })).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "已删除项目" }));
    const dialog = await screen.findByRole("dialog", { name: "已删除项目" });
    await user.click(await within(dialog).findByRole("button", { name: "恢复「Old」" }));

    expect(await within(dialog).findByRole("button", { name: "恢复「Other」" })).toBeInTheDocument();
  });

  it("restores a deleted project under a new name when the original is taken, and reloads the grid", async () => {
    vi.spyOn(API, "listProjects")
      .mockResolvedValueOnce({ projects: [summary("demo", { title: "New" })] })
      .mockResolvedValueOnce({
        projects: [summary("demo", { title: "New" }), summary("demo-2", { title: "Old" })],
      });
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockResolvedValue({ name: "demo-2" });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "已删除项目" }));
    const dialog = await screen.findByRole("dialog", { name: "已删除项目" });
    await user.click(await within(dialog).findByRole("button", { name: "恢复「Old」" }));

    expect(API.restoreDeletedProject).toHaveBeenCalledWith("demo#deleted-20261020T080000Z");
    expect(await within(dialog).findByText("没有已删除项目")).toBeInTheDocument();
    await waitFor(() => {
      expect(useAppStore.getState().toast?.text).toBe("原名已被占用，「Old」已恢复为 demo-2");
    });
    await waitFor(() => expect(API.listProjects).toHaveBeenCalledTimes(2));
  });

  it("does not report a restore as successful when the project list fails to reload", async () => {
    vi.spyOn(API, "listProjects")
      .mockResolvedValueOnce({ projects: [] })
      .mockRejectedValueOnce(new Error("network down"));
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "restoreDeletedProject").mockResolvedValue({ name: "demo" });
    const toasts: string[] = [];
    const unsubscribe = useAppStore.subscribe((state, previous) => {
      if (state.toast && state.toast !== previous.toast) toasts.push(state.toast.text);
    });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "已删除项目" }));
    const dialog = await screen.findByRole("dialog", { name: "已删除项目" });
    await user.click(await within(dialog).findByRole("button", { name: "恢复「Old」" }));

    await waitFor(() => expect(toasts).toEqual(["项目列表加载失败：network down"]));
    unsubscribe();
  });

  it("purges a deleted project only after a second confirmation", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "listDeletedProjects")
      .mockResolvedValueOnce({ projects: [deletedDemo], retention_days: 30 })
      .mockResolvedValue({ projects: [], retention_days: 30 });
    vi.spyOn(API, "purgeDeletedProject").mockResolvedValue({ success: true });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "已删除项目" }));
    const dialog = await screen.findByRole("dialog", { name: "已删除项目" });
    await user.click(await within(dialog).findByRole("button", { name: "彻底删除「Old」" }));
    const confirm = await screen.findByRole("alertdialog", { name: "彻底删除「Old」？" });
    expect(API.purgeDeletedProject).not.toHaveBeenCalled();

    await user.click(within(confirm).getByRole("button", { name: "彻底删除" }));

    expect(API.purgeDeletedProject).toHaveBeenCalledWith("demo#deleted-20261020T080000Z");
    expect(await within(dialog).findByText("没有已删除项目")).toBeInTheDocument();
  });

  it("exports the chosen scope of a card's project", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("second", { title: "Second" })] });
    vi.spyOn(API, "requestExportToken").mockResolvedValue({
      download_token: "token",
      expires_in: 300,
      diagnostics: { blocking: [], auto_fixed: [], warnings: [] },
    });
    const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    renderPage();
    const user = await openCardMenu("Second");
    await user.click(await screen.findByRole("menuitem", { name: "导出" }));
    const dialog = await screen.findByRole("dialog", { name: "选择导出范围" });
    await user.click(within(dialog).getByRole("radio", { name: /全部数据/ }));
    await user.click(within(dialog).getByRole("button", { name: "导出" }));

    await waitFor(() => expect(API.requestExportToken).toHaveBeenCalledWith("second", "full"));
    expect(download).toHaveBeenCalled();
    expect(useAppStore.getState().toast).toBeNull();
  });

  it("goes straight into an imported project when the import is clean", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "importProject").mockResolvedValue(importResult("imported-demo", { auto_fixed: [], warnings: [] }));

    const { container, location } = renderPage();
    await screen.findByText("还没有项目");
    const file = chooseZip(container);

    await waitFor(() => expect(location.history?.at(-1)).toBe("/app/projects/imported-demo"));
    expect(API.importProject).toHaveBeenCalledWith(file, "prompt", { confirmReport: false });
    expect(useAppStore.getState().toast).toBeNull();
  });

  it("shows import diagnostics before entering the imported project", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "importProject").mockResolvedValue(
      importResult("imported-demo", {
        auto_fixed: [{ code: "missing_clues_field", message: "segments[0]: 补全缺失字段 clues_in_segment" }],
        warnings: [{ code: "validation_warning", message: "发现未识别的附加文件/目录：extras" }],
      }),
    );

    const { container, location } = renderPage();
    await screen.findByText("还没有项目");
    chooseZip(container);

    expect(await screen.findByText("导入诊断")).toBeInTheDocument();
    expect(useAppStore.getState().toast?.text).toContain("自动修复");
    expect(location.history?.at(-1)).toBe("/app/projects");
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(location.history?.at(-1)).toBe("/app/projects/imported-demo"));
  });

  it("lists the blocking problems when an import fails with diagnostics", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "importProject").mockRejectedValue(
      importError("导入包校验失败", {
        diagnostics: {
          blocking: [{ code: "validation_error", message: "缺少 project.json" }],
          auto_fixable: [],
          warnings: [],
        },
      }),
    );

    const { container } = renderPage();
    await screen.findByText("还没有项目");
    chooseZip(container, "broken.zip");

    expect(await screen.findByText("导入失败诊断")).toBeInTheDocument();
    expect(screen.getByText("缺少 project.json")).toBeInTheDocument();
  });

  it("tells why an import failed when the response carries no diagnostics", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "importProject").mockRejectedValue(
      importError("上传文件过大", { diagnostics: { blocking: [], auto_fixable: [], warnings: [] } }),
    );

    const { container } = renderPage();
    await screen.findByText("还没有项目");
    chooseZip(container, "huge.zip");

    await waitFor(() => {
      expect(useAppStore.getState().toast?.text).toBe("项目导入失败：上传文件过大");
    });
    expect(screen.queryByText("导入失败诊断")).not.toBeInTheDocument();
  });

  it("asks how to resolve a duplicate project ID, then imports under a new ID", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("demo", { title: "Demo" })] });
    vi.spyOn(API, "importProject")
      .mockRejectedValueOnce(importError("检测到项目编号冲突", { status: 409, conflict_project_name: "demo" }))
      .mockResolvedValueOnce(importResult("demo-renamed", { auto_fixed: [], warnings: [] }));

    const { container, location } = renderPage();
    await projectList();
    const file = chooseZip(container);

    const dialog = await screen.findByRole("alertdialog", { name: "项目 ID 已存在" });
    expect(dialog).toHaveTextContent("项目 ID「demo」已被现有项目占用");
    fireEvent.click(within(dialog).getByRole("button", { name: "自动重命名导入" }));

    await waitFor(() => expect(API.importProject).toHaveBeenNthCalledWith(2, file, "rename", { confirmReport: false }));
    await waitFor(() => expect(location.history?.at(-1)).toBe("/app/projects/demo-renamed"));
  });
  it("asks to confirm the upgrade report before the imported project appears", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "importProject")
      .mockRejectedValueOnce(
        importError("导入包升级时调整了部分内容，请确认后再导入", {
          status: 409,
          confirmation_required: true,
          migration_report: UPGRADE_REPORT,
          migration_report_episodes: [{ episode: 3, title: "雨夜" }],
        }),
      )
      .mockResolvedValueOnce(importResult("demo", { auto_fixed: [], warnings: [] }));

    const { container, location } = renderPage();
    await screen.findByText("还没有项目");
    const file = chooseZip(container);

    const dialog = await screen.findByRole("alertdialog", { name: "导入前请确认" });
    expect(within(dialog).getByText("雨夜的剧本从 scripts/custom.json 移到 scripts/episode_3.json。")).toBeInTheDocument();
    expect(API.listProjects).toHaveBeenCalledTimes(1);
    fireEvent.click(within(dialog).getByRole("button", { name: "确认导入" }));

    await waitFor(() => expect(API.importProject).toHaveBeenNthCalledWith(2, file, "prompt", { confirmReport: true }));
    await waitFor(() => expect(location.history?.at(-1)).toBe("/app/projects/demo"));
  });

  it("imports nothing when the upgrade report is cancelled", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
    vi.spyOn(API, "importProject").mockRejectedValueOnce(
      importError("导入包升级时调整了部分内容，请确认后再导入", {
        status: 409,
        confirmation_required: true,
        migration_report: UPGRADE_REPORT,
      }),
    );

    const { container, location } = renderPage();
    await screen.findByText("还没有项目");
    chooseZip(container);

    const dialog = await screen.findByRole("alertdialog", { name: "导入前请确认" });
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));

    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(API.importProject).toHaveBeenCalledTimes(1);
    expect(location.history?.at(-1)).toBe("/app/projects");
  });

  it("keeps the confirmation when the confirmed import then hits a duplicate project ID", async () => {
    vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [summary("demo", { title: "Demo" })] });
    vi.spyOn(API, "importProject")
      .mockRejectedValueOnce(
        importError("导入包升级时调整了部分内容，请确认后再导入", {
          status: 409,
          confirmation_required: true,
          migration_report: UPGRADE_REPORT,
        }),
      )
      .mockRejectedValueOnce(importError("检测到项目编号冲突", { status: 409, conflict_project_name: "demo" }))
      .mockResolvedValueOnce(importResult("demo-renamed", { auto_fixed: [], warnings: [] }));

    const { container } = renderPage();
    await projectList();
    const file = chooseZip(container);

    fireEvent.click(
      within(await screen.findByRole("alertdialog", { name: "导入前请确认" })).getByRole("button", { name: "确认导入" }),
    );
    fireEvent.click(
      within(await screen.findByRole("alertdialog", { name: "项目 ID 已存在" })).getByRole("button", {
        name: "自动重命名导入",
      }),
    );

    await waitFor(() => expect(API.importProject).toHaveBeenNthCalledWith(3, file, "rename", { confirmReport: true }));
  });

  describe("when the user has left the lobby before the import finishes", () => {
    async function leaveWhileImporting() {
      vi.spyOn(API, "listProjects").mockResolvedValue({ projects: [] });
      let resolve!: (value: Awaited<ReturnType<typeof API.importProject>>) => void;
      let reject!: (error: Error) => void;
      vi.spyOn(API, "importProject").mockImplementation(
        () =>
          new Promise((res, rej) => {
            resolve = res;
            reject = rej;
          }),
      );
      const { container, location, unmount } = renderPage();
      await screen.findByText("还没有项目");
      chooseZip(container);
      await waitFor(() => expect(API.importProject).toHaveBeenCalledTimes(1));
      unmount();
      return { location, resolve: (v: Awaited<ReturnType<typeof API.importProject>>) => act(async () => resolve(v)), reject: (e: Error) => act(async () => reject(e)) };
    }

    it("does not navigate after a clean import, and offers to open the new project", async () => {
      const { location, resolve } = await leaveWhileImporting();
      await resolve(importResult("imported-demo", { auto_fixed: [], warnings: [] }));

      expect(location.history?.at(-1)).toBe("/app/projects");
      const toast = useAppStore.getState().toast;
      expect(toast?.tone).toBe("success");
      expect(toast?.text).toBe("项目「Imported Demo」已导入");
      expect(toast?.action?.label).toBe("打开项目");
      act(() => toast?.action?.onClick());
      expect(location.history?.at(-1)).toBe("/app/projects/imported-demo");
    });

    it("reports the auto-fixed issues in the toast instead of a dialog", async () => {
      const { location, resolve } = await leaveWhileImporting();
      await resolve(
        importResult("imported-demo", {
          auto_fixed: [{ code: "missing_clues_field", message: "补全缺失字段" }],
          warnings: [],
        }),
      );

      expect(location.history?.at(-1)).toBe("/app/projects");
      expect(useAppStore.getState().toast?.text).toContain("自动修复 1 个问题");
      expect(useAppStore.getState().toast?.action?.label).toBe("打开项目");
    });

    it("says the import failed and what to do next", async () => {
      const { reject } = await leaveWhileImporting();
      await reject(
        importError("导入包校验失败", {
          diagnostics: { blocking: [{ code: "validation_error", message: "缺少 project.json" }], auto_fixable: [], warnings: [] },
        }),
      );

      const toast = useAppStore.getState().toast;
      expect(toast?.tone).toBe("error");
      expect(toast?.text).toBe("项目导入失败：导入包校验失败。回到项目大厅可以重新导入。");
    });

    it("says the import did not happen because of a duplicate project ID", async () => {
      const { reject } = await leaveWhileImporting();
      await reject(importError("检测到项目编号冲突", { status: 409, conflict_project_name: "demo" }));

      const toast = useAppStore.getState().toast;
      expect(toast?.tone).toBe("warning");
      expect(toast?.text).toContain("项目未导入");
      expect(toast?.text).toContain("项目 ID「demo」已被现有项目占用");
    });

    it("says the import needs the upgrade report confirmed", async () => {
      const { reject } = await leaveWhileImporting();
      await reject(
        importError("导入包升级时调整了部分内容，请确认后再导入", {
          status: 409,
          confirmation_required: true,
          migration_report: UPGRADE_REPORT,
        }),
      );

      const toast = useAppStore.getState().toast;
      expect(toast?.tone).toBe("warning");
      expect(toast?.text).toContain("需要确认");
    });
  });
});
