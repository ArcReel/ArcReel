import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import "@/i18n";
import { API, ApiRequestError } from "@/api";
import { MemoryWorkspace } from "./MemoryWorkspace";
import type { MemoryFact } from "@/types/agent/agent-memory";

const fact: MemoryFact = {
  id: "1", text: "手持摄影", kind: "style", previous: null, why: "纪实感",
  scope: "global", project_name: null, status: "active", origin: "user", created_at: "", updated_at: "2026-12-18T12:00:00Z",
};
const overview = { enabled: true, global_enabled: true, facts: [fact], archived_facts: [], archived_count: 0, total_active: 1, overflow_count: 0 };

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

describe("MemoryWorkspace", () => {
  it("防抖后用服务端多词搜索结果，再按类型筛选", async () => {
    const search = vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({
      ...overview, facts: [fact, { ...fact, id: "2", text: "广角" }],
    }).mockResolvedValue(overview);
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    const field = await screen.findByRole("searchbox");
    fireEvent.change(field, { target: { value: "纪实" } });
    fireEvent.change(field, { target: { value: "纪实 手持" } });
    await waitFor(() => expect(screen.queryByText("广角")).not.toBeInTheDocument());
    expect(search).toHaveBeenCalledTimes(2);
    expect(search).toHaveBeenLastCalledWith({ level: "user" }, expect.objectContaining({ q: "纪实 手持" }));
    expect(screen.getByText(fact.text)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "偏好" }));
    expect(screen.getByText("没有匹配的记忆")).toBeInTheDocument();
    fireEvent.click(screen.getByText("清除筛选"));
    expect(field).toHaveValue("");
  });

  it("搜索后新增记忆只立即请求一次未筛选的列表", async () => {
    const search = vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    vi.spyOn(API, "saveMemoryFact").mockResolvedValue(fact);
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    const field = await screen.findByRole("searchbox");
    vi.useFakeTimers();
    fireEvent.change(field, { target: { value: "纪实" } });
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    search.mockClear();
    fireEvent.click(screen.getByText("手动补充"));
    fireEvent.change(screen.getByLabelText("记忆内容"), { target: { value: "广角" } });
    await act(async () => { fireEvent.click(screen.getByText("保存")); });
    expect(field).toHaveValue("");
    expect(search).toHaveBeenCalledExactlyOnceWith({ level: "user" }, expect.objectContaining({ q: "" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    expect(search).toHaveBeenCalledTimes(1);
  });

  it("全局关闭时项目不能开启或展示记忆", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue({ ...overview, global_enabled: false });
    render(<MemoryWorkspace scope={{ level: "project", projectName: "demo" }} />);
    expect(await screen.findByText("全局记忆已关闭")).toBeInTheDocument();
    expect(screen.getByRole("switch")).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("link", { name: "前往全局记忆设置" })).toHaveAttribute("href", "/app/settings?section=agent-memory");
    expect(screen.queryByText("手持摄影")).not.toBeInTheDocument();
  });

  it("新增内容重复时保留草稿，选择编辑后载入已有记忆的最新字段", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({ ...overview, facts: [], total_active: 0 }).mockResolvedValue(overview);
    const save = vi.spyOn(API, "saveMemoryFact").mockRejectedValueOnce(
      new ApiRequestError("duplicate", { code: "memory_duplicate", existing_id: fact.id }, 409),
    ).mockResolvedValue(fact);
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    fireEvent.click(await screen.findByText("手动补充"));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("记忆内容"), { target: { value: " 手持摄影 " } });
    fireEvent.click(dialog.getByText("保存"));
    expect(await dialog.findByRole("alert")).toHaveTextContent("这条记忆已存在");
    expect(dialog.getByLabelText("记忆内容")).toHaveValue(" 手持摄影 ");
    expect(dialog.getByText("保存")).toBeDisabled();
    fireEvent.click(dialog.getByText("编辑已有记忆"));
    expect(dialog.getByRole("heading")).toHaveTextContent("编辑记忆");
    expect(dialog.getByLabelText("记忆内容")).toHaveValue(fact.text);
    expect(dialog.getByLabelText("原因（选填）")).toHaveValue(fact.why);
    expect(dialog.getByRole("button", { name: "风格" })).toHaveAttribute("aria-pressed", "true");
    expect(dialog.queryByRole("switch")).not.toBeInTheDocument();
    expect(save).toHaveBeenCalledTimes(1);
    fireEvent.click(dialog.getByText("保存"));
    expect(save).toHaveBeenLastCalledWith({ level: "user" }, {
      text: fact.text, kind: fact.kind, why: fact.why,
    }, fact.id);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("展示来源和摘要溢出，撤销最后一次修改", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({
      ...overview, overflow_count: 2, facts: [{ ...fact, text: "广角", origin: "agent", previous: fact }],
    }).mockResolvedValue(overview);
    const undo = vi.spyOn(API, "revertMemoryFact").mockResolvedValue(fact);
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    expect(await screen.findByText(/摘要未收录的 2/)).toBeInTheDocument();
    expect(screen.getByRole("article")).toHaveTextContent("Agent");
    fireEvent.click(screen.getByRole("button", { name: "撤销修改" }));
    expect(await screen.findByText(fact.text)).toBeInTheDocument();
    expect(undo).toHaveBeenCalledWith({ level: "user" }, fact.id, "undo");
    expect(screen.queryByText(/摘要未收录/)).not.toBeInTheDocument();
    expect(screen.queryByText("撤销修改")).not.toBeInTheDocument();
  });

  it("项目加载时用骨架占位，数据返回后移除", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    render(<MemoryWorkspace scope={{ level: "project", projectName: "demo" }} />);
    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
    await screen.findByText(fact.text);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it.each(["手动补充", "编辑"])("%s 关闭动画期间保留表单内容", async (action) => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    fireEvent.click(await screen.findByRole("button", { name: action }));
    const popup = screen.getByRole("dialog");
    popup.getAnimations = () => [];
    fireEvent.change(within(popup).getByLabelText("记忆内容"), { target: { value: "保留到淡出结束" } });
    fireEvent.click(within(popup).getByText("取消"));
    expect(popup).toBeInTheDocument();
    expect(popup).toHaveAttribute("inert");
    expect(within(popup).getByLabelText("记忆内容")).toHaveValue("保留到淡出结束");
    await waitFor(() => expect(popup).not.toBeInTheDocument());
  });

  it("项目开关不改动全局开关", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    const change = vi.spyOn(API, "setMemoryEnabled").mockResolvedValue({ ...overview, enabled: false, facts: [] });
    const scope = { level: "project", projectName: "demo" } as const;
    render(<MemoryWorkspace scope={scope} />);
    fireEvent.click(await screen.findByRole("switch"));
    expect(await screen.findByText("记忆已关闭")).toBeInTheDocument();
    expect(change).toHaveBeenCalledWith(scope, false);
    expect(screen.queryByText("手持摄影")).not.toBeInTheDocument();
  });

  it.each(["撤销", "恢复"])("归档后可以%s", async (action) => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce(overview)
      .mockResolvedValueOnce({ ...overview, facts: [], total_active: 0, archived_count: 1, archived_facts: [{ ...fact, status: "archived" }] })
      .mockResolvedValue(overview);
    vi.spyOn(API, "deleteMemoryFact").mockResolvedValue({ archived: fact.id });
    const restore = vi.spyOn(API, "revertMemoryFact").mockResolvedValue(fact);
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    fireEvent.click(await screen.findByRole("button", { name: "归档" }));
    const archive = await screen.findByRole("button", { name: "已归档 (1)" });
    expect(API.deleteMemoryFact).toHaveBeenCalledWith({ level: "user" }, fact.id);
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(screen.getByText(/在对话中直接说/)).toBeInTheDocument();
    expect(screen.queryByText("清除筛选")).not.toBeInTheDocument();
    if (action === "恢复") fireEvent.click(archive);
    fireEvent.click(screen.getByRole("button", { name: action }));
    expect(await screen.findByRole("button", { name: "归档" })).toBeInTheDocument();
    expect(restore).toHaveBeenCalledWith({ level: "user" }, fact.id, "restore");
  });

  it("空状态添加，失败保留草稿，编辑后显示新内容", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({ ...overview, facts: [], total_active: 0 })
      .mockResolvedValueOnce(overview).mockResolvedValue({ ...overview, facts: [{ ...fact, text: "固定机位" }] });
    vi.spyOn(API, "saveMemoryFact").mockRejectedValueOnce(new Error("磁盘已满"))
      .mockResolvedValueOnce(fact).mockResolvedValueOnce({ ...fact, text: "固定机位" });
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    fireEvent.click(await screen.findByText("手动补充"));
    const field = screen.getByLabelText("记忆内容");
    fireEvent.change(field, { target: { value: "手持摄影" } });
    fireEvent.click(screen.getByText("保存"));
    expect(await screen.findByRole("alert")).toHaveTextContent("磁盘已满");
    expect(field).toHaveValue("手持摄影");
    fireEvent.click(screen.getByText("保存"));
    fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
    fireEvent.change(screen.getByLabelText("记忆内容"), { target: { value: "固定机位" } });
    fireEvent.click(screen.getByText("保存"));
    await waitFor(() => expect(screen.getByRole("article")).toHaveTextContent("固定机位"));
    expect(API.saveMemoryFact).toHaveBeenLastCalledWith({ level: "user" }, { text: "固定机位", kind: fact.kind, why: fact.why }, fact.id);
  });

  it("全局与项目空状态给出匹配作用域的引导示例", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue({ ...overview, facts: [], total_active: 0 });
    const { unmount } = render(<MemoryWorkspace scope={{ level: "user" }} />);
    expect(await screen.findByText(/以后所有项目的转场都优先用硬切/)).toBeInTheDocument();
    unmount();
    render(<MemoryWorkspace scope={{ level: "project", projectName: "demo" }} />);
    expect(await screen.findByText(/这部片的转场尽量用硬切/)).toBeInTheDocument();
  });

  it("归档延迟返回期间修改搜索词，刷新仍使用最新搜索词", async () => {
    let finishArchive!: () => void;
    const getFacts = vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    vi.spyOn(API, "deleteMemoryFact").mockImplementationOnce(
      () => new Promise((resolve) => { finishArchive = () => resolve({ archived: fact.id }); }),
    );
    render(<MemoryWorkspace scope={{ level: "user" }} />);
    const search = await screen.findByRole("searchbox");
    fireEvent.click(screen.getByRole("button", { name: "归档" }));
    fireEvent.change(search, { target: { value: "夜景" } });
    await waitFor(() => expect(getFacts).toHaveBeenLastCalledWith({ level: "user" }, expect.objectContaining({ q: "夜景" })));
    getFacts.mockClear();
    finishArchive();
    await waitFor(() => expect(getFacts).toHaveBeenLastCalledWith({ level: "user" }, expect.objectContaining({ q: "夜景" })));
  });
});
