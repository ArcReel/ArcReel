import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAgentMemory } from "@/hooks/useAgentMemory";
import type { AgentMemoryOverview } from "@/types/agent/agent-memory";

const OVERVIEW: AgentMemoryOverview = {
  path: "/data/users/default/memory",
  index: { exists: true, line_count: 3, byte_size: 120, over_limit: false },
  files: [
    {
      name: "tone.md",
      size: 128,
      modified_at: "2026-09-01T03:58:41.123456+00:00",
      frontmatter: { name: "tone", description: "配音口味", type: "user" },
    },
  ],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useAgentMemory", () => {

  it("换项目后新目录响应到达前不露出旧目录的内容", async () => {
    const other: AgentMemoryOverview = { ...OVERVIEW, path: "/projects/b/.arcreel/memory", files: [] };
    let resolveB: ((value: AgentMemoryOverview) => void) | null = null;
    vi.spyOn(API, "getAgentMemory")
      .mockResolvedValueOnce(OVERVIEW)
      .mockImplementationOnce(
        () =>
          new Promise<AgentMemoryOverview>((resolve) => {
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
    vi.spyOn(API, "getAgentMemory")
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

  it("删除或清空成功后即使刷新失败也不再列出已移除的文件", async () => {
    vi.spyOn(API, "getAgentMemory")
      .mockResolvedValueOnce(OVERVIEW)
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"));
    const { result } = renderHook(() => useAgentMemory({ level: "user" }));
    await waitFor(() => expect(result.current.overview).toEqual(OVERVIEW));

    await act(async () => {
      result.current.forget("tone.md");
      await result.current.reload();
    });
    expect(result.current.error).toBe("offline");
    expect(result.current.overview?.files).toEqual([]);
    expect(result.current.overview?.index.exists).toBe(true);

    await act(async () => {
      result.current.forget();
      await result.current.reload();
    });
    expect(result.current.overview?.index.exists).toBe(false);
  });
});
