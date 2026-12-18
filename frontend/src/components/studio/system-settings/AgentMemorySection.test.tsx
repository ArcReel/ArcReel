import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import "@/i18n";
import { API, ApiRequestError } from "@/api";
import { MemoryWorkspace } from "../shared/memory/MemoryWorkspace";
import type { MemoryFact } from "@/types/agent/agent-memory";
import { AgentMemorySection } from "./AgentMemorySection";

const fact: MemoryFact = {
  id: "1", text: "手持摄影", kind: "style", pinned: true, why: "纪实感",
  scope: "global", project_name: null, status: "active", origin: "user", created_at: "", updated_at: "",
};
const overview = { enabled: true, global_enabled: true, facts: [fact] };

afterEach(() => vi.restoreAllMocks());

describe("AgentMemorySection", () => {
  it("按类型、原因和置顶状态组合筛选，取消置顶后移出结果", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({
      ...overview, facts: [fact, { ...fact, id: "2", why: null, text: "广角", pinned: false }],
    }).mockResolvedValue({ ...overview, facts: [{ ...fact, pinned: false }] });
    const save = vi.spyOn(API, "saveMemoryFact").mockResolvedValue({ ...fact, pinned: false });
    render(<AgentMemorySection />);
    const search = await screen.findByRole("searchbox");
    fireEvent.change(search, { target: { value: "纪实" } });
    expect(screen.queryByText("广角")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "偏好" }));
    fireEvent.click(screen.getByText("清除筛选"));
    expect(screen.getByText("广角")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "已置顶" }));
    fireEvent.click(screen.getByRole("button", { name: "取消置顶" }));
    expect(await screen.findByText("没有匹配的记忆")).toBeInTheDocument();
    expect(save).toHaveBeenCalledWith({ level: "user" }, { text: "手持摄影", why: "纪实感", pinned: false, kind: "style" }, "1");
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
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({ ...overview, facts: [] }).mockResolvedValue(overview);
    const save = vi.spyOn(API, "saveMemoryFact").mockRejectedValueOnce(
      new ApiRequestError("duplicate", { code: "memory_duplicate", existing_id: fact.id }, 409),
    ).mockResolvedValue(fact);
    render(<AgentMemorySection />);
    fireEvent.click(await screen.findByText("添加记忆"));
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
    expect(dialog.getByRole("switch")).toBeChecked();
    expect(save).toHaveBeenCalledTimes(1);
    fireEvent.click(dialog.getByText("保存"));
    expect(save).toHaveBeenLastCalledWith({ level: "user" }, {
      text: fact.text, kind: fact.kind, why: fact.why, pinned: true,
    }, fact.id);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("置顶后沿用服务端的类型优先级，重新加载顺序不变", async () => {
    const decision = { ...fact, id: "2", text: "广角", kind: "decision" } as const;
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({
      ...overview, facts: [decision, { ...fact, pinned: false }],
    }).mockResolvedValue({ ...overview, facts: [decision, fact] });
    vi.spyOn(API, "saveMemoryFact").mockResolvedValue(fact);
    const view = render(<AgentMemorySection />);
    fireEvent.click(await screen.findByRole("button", { name: "置顶" }));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "取消置顶" })).toHaveLength(2));
    const order = () => screen.getAllByRole("article").map((card) => card.textContent);
    const pinned = order();
    expect(pinned[0]).toContain(decision.text);
    view.unmount();
    render(<AgentMemorySection />);
    await screen.findByText(fact.text);
    expect(order()).toEqual(pinned);
  });

  it("项目加载时用骨架占位，数据返回后移除", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    render(<MemoryWorkspace scope={{ level: "project", projectName: "demo" }} />);
    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
    await screen.findByText(fact.text);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it.each(["添加记忆", "编辑"])("%s 关闭动画期间保留表单内容", async (action) => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue(overview);
    render(<AgentMemorySection />);
    fireEvent.click(await screen.findByRole("button", { name: action }));
    const popup = screen.getByRole("dialog");
    popup.getAnimations = () => [];
    fireEvent.change(within(popup).getByLabelText("记忆内容"), { target: { value: "保留到淡出结束" } });
    fireEvent.click(within(popup).getByText("取消"));
    expect(popup).toBeInTheDocument();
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

  it("MemoryWorkspace 删除确认期间重试成功时保留新读到的记忆", async () => {
    let finish!: (data: typeof overview) => void;
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce(overview)
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    vi.spyOn(API, "saveMemoryFact").mockResolvedValue({ ...fact, pinned: false });
    vi.spyOn(API, "deleteMemoryFact").mockResolvedValue({ archived: fact.id });
    render(<AgentMemorySection />);
    fireEvent.click(await screen.findByRole("button", { name: "取消置顶" }));
    fireEvent.click(await screen.findByRole("button", { name: "重试" }));
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog");
    const added = { ...fact, id: "2", text: "广角" };
    await act(async () => finish({ ...overview, facts: [fact, added] }));
    fireEvent.click(within(dialog).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(screen.getByRole("article")).toHaveTextContent(added.text);
  });

  it("空状态添加，失败保留草稿，编辑后确认删除", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce({ ...overview, facts: [] })
      .mockResolvedValueOnce(overview).mockResolvedValue({ ...overview, facts: [{ ...fact, text: "固定机位" }] });
    vi.spyOn(API, "saveMemoryFact").mockRejectedValueOnce(new Error("磁盘已满"))
      .mockResolvedValueOnce(fact).mockResolvedValueOnce({ ...fact, text: "固定机位" });
    vi.spyOn(API, "deleteMemoryFact").mockResolvedValue({ archived: "1" });
    render(<AgentMemorySection />);
    fireEvent.click(await screen.findByText("添加记忆"));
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
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(screen.queryByRole("article")).not.toBeInTheDocument());
    expect(screen.getByText("还没有记忆")).toBeInTheDocument();
  });
});
