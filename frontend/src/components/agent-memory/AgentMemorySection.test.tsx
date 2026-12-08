import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import "@/i18n";
import { API } from "@/api";
import { AgentMemorySection } from "@/components/agent-memory/AgentMemorySection";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { createDeferred } from "@/test/deferred";
import { useAppStore } from "@/stores/app-store";
import type { AgentMemoryOverview } from "@/types/agent/agent-memory";
import { memoryEntries, resolveWikiLinkTarget } from "./memory-files";

const USER = { level: "user" } as const;

function overview(patch: Partial<AgentMemoryOverview> = {}): AgentMemoryOverview {
  return {
    path: "/data/users/default/memory",
    index: { exists: true, line_count: 3, byte_size: 120, over_limit: false },
    files: [
      {
        name: "aspect-ratio.md",
        size: 200,
        modified_at: "2026-08-25T02:00:00+00:00",
        frontmatter: { name: "aspect-ratio", description: "创作者的默认画幅偏好", type: "user" },
      },
      {
        name: "feedback-no-plot-changes.md",
        size: 320,
        modified_at: "2026-09-01T02:00:00+00:00",
        frontmatter: { name: "feedback", description: "改稿时不要改动原文情节", type: "feedback" },
      },
    ],
    ...patch,
  };
}

const CONTENT: Record<string, string> = {
  "MEMORY.md": "- [画幅偏好](aspect-ratio.md)\n",
  "aspect-ratio.md": "---\nname: aspect-ratio\n---\n\n默认竖屏\n",
  "feedback-no-plot-changes.md": "---\nname: feedback\n---\n\n不改情节\n",
};

function searchHit(filename: string) {
  return {
    filename, title: filename, description: null, memory_type: null,
    score: 1, line: 1, snippet: "story", links: [], modified_at: "2026-09-02T02:00:00Z",
  };
}

function renderSection(search = "section=agent-memory") {
  const location = memoryLocation({ path: "/app/settings", searchPath: search, record: true });
  render(
    <Router hook={location.hook}>
      <LeaveGuardProvider>
        <AgentMemorySection />
      </LeaveGuardProvider>
    </Router>,
  );
  return location;
}

/** 二级栏标准档的文件列表（jsdom 不跑容器查询，紧凑档的同名列表也在 DOM 里）。 */
async function fileList() {
  const [standard] = await screen.findAllByRole("list", { name: "记忆文件" });
  return standard;
}

const lastSearch = (location: ReturnType<typeof memoryLocation>) =>
  new URLSearchParams(location.history.at(-1)?.split("?")[1] ?? "");

beforeEach(() => {
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.restoreAllMocks();
  vi.spyOn(API, "getAgentMemoryFile").mockImplementation(async (_scope, name) => CONTENT[name] ?? "");
});

describe("AgentMemorySection", () => {
  it("索引置顶并显示行数，记忆文件按修改时间倒序并带说明；默认打开第一项", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    renderSection();

    const links = within(await fileList()).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual([
      "MEMORY.md索引 3/200 行",
      "feedback-no-plot-changes.md改稿时不要改动原文情节",
      "aspect-ratio.md创作者的默认画幅偏好",
      "新建记忆文件",
    ]);
    expect(links[0]).toHaveAttribute("aria-current", "page");
    expect(await screen.findByRole("textbox", { name: "MEMORY.md" })).toHaveValue(CONTENT["MEMORY.md"]);
    expect(screen.getByText("/data/users/default/memory/MEMORY.md")).toBeInTheDocument();
    expect(API.getAgentMemory).toHaveBeenCalledWith(USER, expect.anything());
  });

  it("索引超出行数上限时用文字标明", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(
      overview({ index: { exists: true, line_count: 240, byte_size: 30000, over_limit: true } }),
    );
    renderSection();

    expect(within(await fileList()).getByText("索引 240/200 行，超出上限")).toBeInTheDocument();
  });

  it("记忆文件的页头显示类型与修改时间", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    renderSection("section=agent-memory&file=feedback-no-plot-changes.md");

    await screen.findByRole("textbox", { name: "feedback-no-plot-changes.md" });
    expect(screen.getByRole("heading", { level: 2, name: "feedback-no-plot-changes.md" })).toBeInTheDocument();
    expect(screen.getByText("反馈")).toBeInTheDocument();
    expect(screen.getByText(/^修改于 /)).toBeInTheDocument();
  });

  it("修改后出现内联提示条，保存整段 PUT 回去并重取列表，不弹提示", async () => {
    const getMemory = vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const save = vi.spyOn(API, "saveAgentMemoryFile").mockResolvedValue({ name: "MEMORY.md" });
    renderSection();

    const editor = await screen.findByRole("textbox", { name: "MEMORY.md" });
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    fireEvent.change(editor, { target: { value: "- [新条目](new.md)\n" } });
    expect(screen.getByText("有未保存的修改")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(save).toHaveBeenCalledWith(USER, "MEMORY.md", "- [新条目](new.md)\n"));
    expect(await screen.findByText("已保存")).toBeInTheDocument();
    expect(getMemory).toHaveBeenCalledTimes(2);
    expect(useAppStore.getState().toast).toBeNull();
  });

  it("保存进行中禁用删除与更多操作，失败后恢复操作", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const pending = createDeferred<{ name: string }>();
    vi.spyOn(API, "saveAgentMemoryFile").mockReturnValue(pending.promise);
    const remove = vi.spyOn(API, "deleteAgentMemoryFile").mockResolvedValue({ name: "MEMORY.md" });
    const clear = vi.spyOn(API, "clearAgentMemory").mockResolvedValue({ cleared: true });
    renderSection();

    fireEvent.change(await screen.findByRole("textbox", { name: "MEMORY.md" }), { target: { value: "新的记忆" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    const deleteButton = screen.getByRole("button", { name: "删除" });
    const moreButton = screen.getByRole("button", { name: "更多操作" });
    expect(deleteButton).toBeDisabled();
    expect(moreButton).toBeDisabled();
    fireEvent.click(deleteButton);
    fireEvent.click(moreButton);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();
    expect(remove).not.toHaveBeenCalled();
    expect(clear).not.toHaveBeenCalled();

    pending.reject(new Error("磁盘已满"));
    expect(await screen.findByRole("alert")).toHaveTextContent("磁盘已满");
    expect(deleteButton).toBeEnabled();
    expect(moreButton).toBeEnabled();
  });

  it("保存失败时提示条显示原因，修改保留", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    vi.spyOn(API, "saveAgentMemoryFile").mockRejectedValue(new Error("磁盘已满"));
    renderSection();

    const editor = await screen.findByRole("textbox", { name: "MEMORY.md" });
    fireEvent.change(editor, { target: { value: "改过的内容" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("磁盘已满");
    expect(editor).toHaveValue("改过的内容");
  });

  it("有未保存修改时切换文件先询问；放弃修改后打开另一个文件", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const location = renderSection();

    fireEvent.change(await screen.findByRole("textbox", { name: "MEMORY.md" }), { target: { value: "改过的内容" } });
    fireEvent.click(within(await fileList()).getByRole("link", { name: /^aspect-ratio\.md/ }));

    const dialog = await screen.findByRole("alertdialog", { name: "「MEMORY.md」有未保存的修改" });
    expect(lastSearch(location).get("file")).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "放弃修改" }));

    expect(await screen.findByRole("textbox", { name: "aspect-ratio.md" })).toHaveValue(CONTENT["aspect-ratio.md"]);
    expect(lastSearch(location).get("file")).toBe("aspect-ratio.md");
  });

  it("文件读取失败时就地显示原因，可以重试", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const read = vi.spyOn(API, "getAgentMemoryFile").mockRejectedValueOnce(new Error("文件不存在"));
    renderSection();

    expect(await screen.findByRole("alert")).toHaveTextContent("文件不存在");
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("textbox", { name: "MEMORY.md" })).toHaveValue(CONTENT["MEMORY.md"]);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("新建在途时切到别的文件：创建完成后刷新列表，但不把人拉回新文件", async () => {
    const getMemory = vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const pending = createDeferred<{ name: string }>();
    vi.spyOn(API, "saveAgentMemoryFile").mockReturnValue(pending.promise);
    const location = renderSection();

    fireEvent.click(within(await fileList()).getByRole("link", { name: "新建记忆文件" }));
    fireEvent.change(await screen.findByRole("textbox", { name: "文件名" }), { target: { value: "tone.md" } });
    fireEvent.click(screen.getByRole("button", { name: "创建" }));
    fireEvent.click(within(await fileList()).getByRole("link", { name: /^aspect-ratio\.md/ }));
    await waitFor(() => expect(lastSearch(location).get("file")).toBe("aspect-ratio.md"));
    const loads = getMemory.mock.calls.length;

    pending.resolve({ name: "tone.md" });
    await waitFor(() => expect(getMemory.mock.calls.length).toBeGreaterThan(loads));
    expect(lastSearch(location).get("file")).toBe("aspect-ratio.md");
  });

  it("新建：文件名不合规或重名时就地报错、不发请求；创建后选中新文件", async () => {
    const getMemory = vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const save = vi.spyOn(API, "saveAgentMemoryFile").mockResolvedValue({ name: "tone.md" });
    const location = renderSection();

    fireEvent.click(within(await fileList()).getByRole("link", { name: "新建记忆文件" }));
    const input = await screen.findByRole("textbox", { name: "文件名" });
    const create = screen.getByRole("button", { name: "创建" });

    fireEvent.change(input, { target: { value: "../escape.md" } });
    fireEvent.click(create);
    expect(await screen.findByRole("alert")).toHaveTextContent(/以 \.md 结尾/);
    fireEvent.change(input, { target: { value: "aspect-ratio.md" } });
    fireEvent.click(create);
    expect(await screen.findByRole("alert")).toHaveTextContent("已存在同名文件");
    fireEvent.change(input, { target: { value: "memory.md" } });
    fireEvent.click(create);
    expect(await screen.findByRole("alert")).toHaveTextContent("已存在同名文件");
    expect(save).not.toHaveBeenCalled();

    const withTone = overview();
    withTone.files.push({
      name: "tone.md",
      size: 80,
      modified_at: "2026-09-02T02:00:00+00:00",
      frontmatter: { name: "tone", description: "这条记忆的一句话说明", type: "user" },
    });
    getMemory.mockResolvedValue(withTone);
    fireEvent.change(input, { target: { value: "tone.md" } });
    fireEvent.click(create);

    await waitFor(() => expect(lastSearch(location).get("file")).toBe("tone.md"));
    const [scope, filename, content] = save.mock.calls[0];
    expect(scope).toEqual(USER);
    expect(filename).toBe("tone.md");
    expect(content).toMatch(/^---\nname: tone\n/);
    expect(content).toContain("type: user");
    expect(await screen.findByRole("heading", { level: 2, name: "tone.md" })).toBeInTheDocument();
  });

  it("删除先确认，确认后删除并回到列表第一项", async () => {
    const getMemory = vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const remove = vi.spyOn(API, "deleteAgentMemoryFile").mockResolvedValue({ name: "aspect-ratio.md" });
    renderSection("section=agent-memory&file=aspect-ratio.md");

    await screen.findByRole("textbox", { name: "aspect-ratio.md" });
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog", { name: "删除 aspect-ratio.md？" });
    expect(within(dialog).getByText(/正在进行的会话不受影响/)).toBeInTheDocument();
    expect(remove).not.toHaveBeenCalled();

    getMemory.mockResolvedValue(overview({ files: overview().files.slice(1) }));
    fireEvent.click(within(dialog).getByRole("button", { name: "删除" }));

    await waitFor(() => expect(remove).toHaveBeenCalledWith(USER, "aspect-ratio.md"));
    expect(await screen.findByRole("textbox", { name: "MEMORY.md" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("删除失败时对话框保持打开并显示原因", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    vi.spyOn(API, "deleteAgentMemoryFile").mockRejectedValue(new Error("权限不足"));
    renderSection();

    await screen.findByRole("textbox", { name: "MEMORY.md" });
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog", { name: "删除 MEMORY.md？" });
    fireEvent.click(within(dialog).getByRole("button", { name: "删除" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("权限不足");
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  });

  it("从更多操作清空全部记忆，确认后清空并显示新建表单", async () => {
    const getMemory = vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    const clear = vi.spyOn(API, "clearAgentMemory").mockResolvedValue({ cleared: true });
    renderSection();

    await screen.findByRole("textbox", { name: "MEMORY.md" });
    fireEvent.click(screen.getByRole("button", { name: "更多操作" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "清空全部记忆" }));
    const dialog = await screen.findByRole("alertdialog", { name: "清空用户记忆？" });
    expect(within(dialog).getByText(/全部 3 个记忆文件/)).toBeInTheDocument();

    getMemory.mockResolvedValue(
      overview({ index: { exists: false, line_count: 0, byte_size: 0, over_limit: false }, files: [] }),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "清空" }));

    await waitFor(() => expect(clear).toHaveBeenCalledWith(USER));
    expect(await screen.findByRole("heading", { level: 2, name: "新建记忆文件" })).toBeInTheDocument();
    expect(screen.getByText(/Agent 会在创作过程中自动记录/)).toBeInTheDocument();
  });

  it("列表加载失败时显示原因，可以重试", async () => {
    vi.spyOn(API, "getAgentMemory").mockRejectedValueOnce(new Error("网络错误")).mockResolvedValue(overview());
    renderSection();

    expect(await screen.findByRole("alert")).toHaveTextContent("网络错误");
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("textbox", { name: "MEMORY.md" })).toBeInTheDocument();
  });

  it("记忆原文用等宽字体编辑", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    renderSection();

    expect(await screen.findByRole("textbox", { name: "MEMORY.md" })).toHaveClass("font-mono");
  });

  it("支持 LLM Wiki index.md、log.md、可点击 [[wiki-links]] 跳转与实时检索", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(
      overview({
        index: { exists: true, filename: "index.md", line_count: 2, byte_size: 80, over_limit: false },
        log: {
          exists: true,
          filename: "log.md",
          line_count: 4,
          byte_size: 160,
          modified_at: "2026-09-02T02:00:00+00:00",
        },
        files: [
          {
            name: "aspect-ratio.md",
            size: 200,
            modified_at: "2026-08-25T02:00:00+00:00",
            frontmatter: { name: "aspect-ratio", description: "创作者的默认画幅偏好", type: "user" },
            links: ["feedback-no-plot-changes"],
          },
          {
            name: "feedback-no-plot-changes.md",
            size: 320,
            modified_at: "2026-09-01T02:00:00+00:00",
            frontmatter: { name: "feedback", description: "改稿时不要改动原文情节", type: "feedback" },
            links: [],
          },
        ],
      }),
    );
    const searchSpy = vi.spyOn(API, "searchAgentMemory").mockResolvedValue({
      query: "竖屏",
      indexed_files: 4,
      rebuilt: false,
      hits: [
        {
          filename: "aspect-ratio.md",
          title: "aspect-ratio",
          description: "创作者的默认画幅偏好",
          memory_type: "user",
          score: 8.5,
          line: 5,
          snippet: "默认竖屏",
          links: ["feedback-no-plot-changes"],
          modified_at: "2026-08-25T02:00:00+00:00",
        },
      ],
    });
    const rebuildSpy = vi.spyOn(API, "rebuildAgentMemoryIndex").mockResolvedValue({
      rebuilt: true,
      indexed_files: 4,
    });

    renderSection();

    const links = within(await fileList()).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual([
      "index.md索引 2/200 行",
      "log.md变更日志 4 行",
      "feedback-no-plot-changes.md改稿时不要改动原文情节",
      "aspect-ratio.md创作者的默认画幅偏好",
      "新建记忆文件",
    ]);

    fireEvent.change(screen.getByRole("searchbox", { name: "检索记忆" }), { target: { value: "竖屏" } });
    await waitFor(() =>
      expect(searchSpy).toHaveBeenCalledWith(USER, "竖屏", expect.objectContaining({ limit: 20 })),
    );
    const results = await screen.findByRole("region", { name: "记忆检索结果" });
    fireEvent.click(within(results).getByRole("button", { name: /aspect-ratio\.md/ }));

    expect(await screen.findByRole("textbox", { name: "aspect-ratio.md" })).toHaveValue(CONTENT["aspect-ratio.md"]);
    fireEvent.click(screen.getByRole("button", { name: "[[feedback-no-plot-changes]]" }));
    expect(await screen.findByRole("textbox", { name: "feedback-no-plot-changes.md" })).toHaveValue(
      CONTENT["feedback-no-plot-changes.md"],
    );

    fireEvent.click(screen.getByRole("button", { name: "更多操作" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "重建检索索引" }));
    await waitFor(() => expect(rebuildSpy).toHaveBeenCalledWith(USER));
  });

  it("窄栏截断长 Wiki 链接时保留按钮全名，未匹配的目标可聚焦查看全文", async () => {
    const linked = "W".repeat(97);
    const missing = "M".repeat(97);
    const data = overview();
    data.files[0].links = [linked, missing];
    data.files[1].name = linked + ".md";
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(data);
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(800);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(160);
    renderSection("section=agent-memory&file=aspect-ratio.md");
    await screen.findByRole("textbox", { name: "aspect-ratio.md" });
    const button = screen.getByRole("button", { name: "[[" + linked + "]]" });
    expect(button.querySelector("[tabindex='0']")).toBeNull();
    expect(screen.getByText("[[" + missing + "]]")).toHaveAttribute("tabindex", "0");
  });

  it("打开目录外的检索结果后，目录刷新失败仍保留草稿并允许重试", async () => {
    const refresh = createDeferred<AgentMemoryOverview>();
    vi.spyOn(API, "getAgentMemory")
      .mockResolvedValueOnce(overview())
      .mockReturnValueOnce(refresh.promise)
      .mockResolvedValue(overview());
    vi.spyOn(API, "searchAgentMemory").mockResolvedValue({
      query: "story", indexed_files: 1, rebuilt: false, hits: [searchHit("fresh.md")],
    });
    renderSection();

    fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "story" } });
    fireEvent.click(await screen.findByRole("button", { name: /fresh\.md/ }));
    const editor = await screen.findByRole("textbox", { name: "fresh.md" });
    fireEvent.change(editor, { target: { value: "未保存的草稿" } });
    refresh.reject(new Error("目录刷新失败"));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("目录刷新失败");
    expect(screen.getByRole("textbox", { name: "fresh.md" })).toHaveValue("未保存的草稿");
    expect(within(await fileList()).getByRole("link", { name: /aspect-ratio/ })).toBeVisible();
    fireEvent.click(within(alert).getByRole("button", { name: "重试" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.getByRole("textbox", { name: "fresh.md" })).toHaveValue("未保存的草稿");
  });

  it("检索可打开尚未列在目录内的文件，文件已删除时显示读取错误", async () => {
    vi.spyOn(API, "getAgentMemory").mockResolvedValue(overview());
    vi.spyOn(API, "searchAgentMemory").mockResolvedValue({
      query: "story", indexed_files: 4, rebuilt: false, hits: [searchHit("fresh.md"), searchHit("gone.md")],
    });
    vi.spyOn(API, "getAgentMemoryFile").mockImplementation(async (_scope, name) => {
      if (name === "gone.md") throw new Error("文件已删除");
      return CONTENT[name] ?? "fresh note";
    });
    renderSection();
    const editor = await screen.findByRole("textbox", { name: "MEMORY.md" });
    fireEvent.change(editor, { target: { value: "draft" } });
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "story" } });
    const results = within(await screen.findByRole("region", { name: "记忆检索结果" }));
    fireEvent.click(results.getByRole("button", { name: /fresh\.md/ }));
    const dialog = await screen.findByRole("alertdialog", { name: "「MEMORY.md」有未保存的修改" });
    fireEvent.click(within(dialog).getByRole("button", { name: "放弃修改" }));
    expect(await screen.findByRole("textbox", { name: "fresh.md" })).toHaveValue("fresh note");
    fireEvent.click(results.getByRole("button", { name: /gone\.md/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("文件已删除");
  });
});

describe("resolveWikiLinkTarget", () => {
  const entries = memoryEntries(overview({
    files: ["foo.md", "foo.md.md", "Plan.md", "plan.md"].map((name) => ({ ...overview().files[0], name })),
  }));
  it("保留后端目标末尾剩下的 .md", () => {
    expect(resolveWikiLinkTarget("foo.md", entries)).toBe("foo.md.md");
  });
  it("先按原名匹配，仅在忽略大小写的结果唯一时回退", () => {
    expect(resolveWikiLinkTarget("plan", entries)).toBe("plan.md");
    expect(resolveWikiLinkTarget("PLAN", entries)).toBeNull();
    expect(resolveWikiLinkTarget("FOO", entries)).toBe("foo.md");
  });
});
