import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAgentMemory } from "@/hooks/useAgentMemory";
import type { MemoryOverview } from "@/types/agent/agent-memory";

const OVERVIEW: MemoryOverview = {
  enabled: true, global_enabled: true, facts: [], total_active: 0, archived_count: 0, overflow_count: 0, archived_facts: [],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useAgentMemory", () => {

  it("替换概览后结束加载并忽略较早的重试响应", async () => {
    let finish!: (data: MemoryOverview) => void;
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce(OVERVIEW)
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const { result } = renderHook(() => useAgentMemory({ level: "user" }));
    await waitFor(() => expect(result.current.overview).toEqual(OVERVIEW));
    act(() => { void result.current.reload(); });
    expect(result.current.loading).toBe(true);
    const saved = { ...OVERVIEW, enabled: false };
    act(() => result.current.replace(saved));
    expect(result.current.loading).toBe(false);
    await act(async () => finish(OVERVIEW));
    expect(result.current.overview).toEqual(saved);
  });

  it("换项目后新目录响应到达前不露出旧目录的内容", async () => {
    const other: MemoryOverview = { ...OVERVIEW, enabled: false };
    let resolveB: ((value: MemoryOverview) => void) | null = null;
    vi.spyOn(API, "getMemoryFacts")
      .mockResolvedValueOnce(OVERVIEW)
      .mockImplementationOnce(
        () =>
          new Promise<MemoryOverview>((resolve) => {
            resolveB = resolve;
          }),
      );
    const { result, rerender } = renderHook(
      ({ project }: { project: string }) => useAgentMemory({ level: "project", projectName: project }),
      { initialProps: { project: "a" } },
    );

    await waitFor(() => expect(result.current.overview).toEqual(OVERVIEW));
    rerender({ project: "b" });

    expect(result.current.overview).toBeNull();
    expect(result.current.loading).toBe(true);

    await act(async () => {
      resolveB?.(other);
    });
    expect(result.current.overview).toEqual(other);
  });

  it("拉取失败时给出可读说明，重试成功后清空错误", async () => {
    vi.spyOn(API, "getMemoryFacts")
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce(OVERVIEW);
    const { result } = renderHook(() => useAgentMemory({ level: "user" }));

    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(result.current.overview).toBeNull();
    expect(result.current.loading).toBe(false);

    await act(async () => {
      await result.current.reload();
    });
    expect(result.current.error).toBeNull();
    expect(result.current.overview).toEqual(OVERVIEW);
  });

  it("防抖期间撤回输入后忽略临时搜索词的重载结果", async () => {
    let finish!: (data: MemoryOverview) => void;
    vi.spyOn(API, "getMemoryFacts").mockResolvedValueOnce(OVERVIEW)
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const { result, rerender } = renderHook(
      (query: string) => useAgentMemory({ level: "user" }, query), { initialProps: "" },
    );
    await waitFor(() => expect(result.current.overview).toEqual(OVERVIEW));
    rerender("夜景");
    act(() => { void result.current.reload(); });
    rerender("");
    await act(async () => finish({ ...OVERVIEW, total_active: 1 }));
    expect(result.current.overview).toEqual(OVERVIEW);
    expect(result.current.loading).toBe(false);
  });

  it("旧闭包触发 reload 时使用最新搜索词，不覆盖新查询", async () => {
    const getFacts = vi.spyOn(API, "getMemoryFacts").mockResolvedValue(OVERVIEW);
    const { result, rerender } = renderHook(
      ({ q }: { q: string }) => useAgentMemory({ level: "user" }, q),
      { initialProps: { q: "" } },
    );
    await waitFor(() => expect(getFacts).toHaveBeenCalledTimes(1));
    const staleReload = result.current.reload;
    rerender({ q: "夜景 35mm" });
    await act(async () => {
      await staleReload();
    });
    expect(getFacts).toHaveBeenLastCalledWith({ level: "user" }, expect.objectContaining({ q: "夜景 35mm" }));
  });

});
