import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useModelCandidates } from "@/hooks/useModelCandidates";
import type { ModelCandidatesResponse } from "@/types/system/system";

const CANDIDATES = {
  video: { default: ["gemini/veo-3"], buckets: { i2v: ["gemini/veo-3"], r2v: [] }, filtered: {} },
  image: { default: ["gemini/imagen-4"], buckets: { t2i: ["gemini/imagen-4"], i2i: [] }, filtered: {} },
} as unknown as ModelCandidatesResponse;

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useModelCandidates", () => {

  it("marks the error state on failure and clears it once a later attempt succeeds", async () => {
    const spy = vi
      .spyOn(API, "getModelCandidates")
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce(CANDIDATES);
    const { result } = renderHook(() => useModelCandidates());

    await act(async () => {
      await result.current.reload();
    });
    expect(result.current.error).toBe(true);
    expect(result.current.candidates).toBeNull();

    await act(async () => {
      await result.current.reload();
    });
    expect(result.current.error).toBe(false);
    expect(result.current.candidates).toEqual(CANDIDATES);
    expect(spy).toHaveBeenCalledTimes(2);
    expect(result.current.retrying).toBe(false);
  });

  it("aborts the in-flight request when a new reload takes over, and keeps the newer result", async () => {
    const signals: AbortSignal[] = [];
    let settleFirst: ((v: ModelCandidatesResponse) => void) | undefined;
    vi.spyOn(API, "getModelCandidates").mockImplementation((options = {}) => {
      if (options.signal) signals.push(options.signal);
      if (signals.length === 1) {
        return new Promise<ModelCandidatesResponse>((resolve) => {
          settleFirst = resolve;
        });
      }
      return Promise.resolve(CANDIDATES);
    });
    const { result } = renderHook(() => useModelCandidates());

    let first: Promise<void>;
    act(() => {
      first = result.current.reload();
    });
    await waitFor(() => expect(result.current.retrying).toBe(true));

    await act(async () => {
      await result.current.reload();
    });
    expect(signals[0].aborted).toBe(true);
    expect(result.current.candidates).toEqual(CANDIDATES);

    const stale = { video: null, image: null } as unknown as ModelCandidatesResponse;
    await act(async () => {
      settleFirst?.(stale);
      await first;
    });
    expect(result.current.candidates).toEqual(CANDIDATES);
    expect(result.current.retrying).toBe(false);
  });
});
