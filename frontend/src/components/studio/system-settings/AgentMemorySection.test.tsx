import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import "@/i18n";
import { API } from "@/api";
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
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue({
      ...overview, facts: [fact, { ...fact, id: "2", why: null, text: "广角", pinned: false }],
    });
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
    expect(screen.queryByText("手持摄影")).not.toBeInTheDocument();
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

  it("空状态添加，失败保留草稿，编辑后确认删除", async () => {
    vi.spyOn(API, "getMemoryFacts").mockResolvedValue({ ...overview, facts: [] });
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
