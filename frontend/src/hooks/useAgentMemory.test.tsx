import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAgentMemory } from "@/hooks/useAgentMemory";
import type { MemoryOverview } from "@/types/agent/agent-memory";

const OVERVIEW: MemoryOverview = {
  enabled: true, global_enabled: true, facts: [],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useAgentMemory", () => {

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

});
