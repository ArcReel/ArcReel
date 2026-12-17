import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";

import "@/i18n";
import { API } from "@/api";
import { AgentMemorySection } from "@/components/studio/system-settings/AgentMemorySection";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { createDeferred } from "@/test/deferred";
import { useAppStore } from "@/stores/app-store";
import type { AgentMemoryOverview } from "@/types/agent/agent-memory";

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
});
