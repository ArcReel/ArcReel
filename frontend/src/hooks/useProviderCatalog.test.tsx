import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { useProviderCatalog } from "@/hooks/useProviderCatalog";
import type { CatalogRefreshResult } from "@/hooks/useProviderCatalog";
import { createDeferred } from "@/test/deferred";
import type { CustomProviderInfo, ProviderInfo } from "@/types";

function preset(id: string): ProviderInfo {
  return {
    id,
    display_name: id,
    description: "",
    status: "ready",
    media_types: ["video"],
    capabilities: [],
    credential_count: 0,
    models: {},
  };
}

function custom(id: number): CustomProviderInfo {
  return {
    id,
    display_name: `custom-${id}`,
    discovery_format: "openai",
    base_url: "https://example.invalid",
    api_key_masked: "sk-***",
    models: [],
    created_at: "2026-01-01T00:00:00Z",
    image_max_workers: null,
    video_max_workers: null,
    audio_max_workers: null,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useProviderCatalog", () => {
  it("shares concurrent reads without letting an unmounted consumer cancel its peer", async () => {
    const response = createDeferred<{ providers: ProviderInfo[] }>();
    const list = vi.spyOn(API, "getProviders").mockReturnValue(response.promise);
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    const first = renderHook(() => useProviderCatalog("zh"));
    const second = renderHook(() => useProviderCatalog("zh"));
    first.unmount();
    await act(async () => response.resolve({ providers: [preset("shared")] }));
    expect(list).toHaveBeenCalledTimes(1);
    expect(second.result.current.providers).toEqual([preset("shared")]);
  });

  it("resolves refresh with the latest custom providers", async () => {
    vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [preset("a")] });
    let saved = false;
    vi.spyOn(API, "listCustomProviders").mockImplementation(() =>
      Promise.resolve({ providers: saved ? [custom(1), custom(2)] : [custom(1)] }),
    );

    const { result } = renderHook(() => useProviderCatalog("zh"));
    await waitFor(() => expect(result.current.customProviders.map((p) => p.id)).toEqual([1]));
    saved = true;

    let returned: CatalogRefreshResult = { status: "aborted" };
    await act(async () => {
      returned = await result.current.refresh();
    });

    expect(returned).toEqual({ status: "ok", customProviders: [custom(1), custom(2)] });
    expect(result.current.customProviders.map((p) => p.id)).toEqual([1, 2]);
  });

  it("does not write back a read that a later one took over", async () => {
    const stale = createDeferred<{ providers: ProviderInfo[] }>();
    let call = 0;
    vi.spyOn(API, "getProviders").mockImplementation(() => {
      call += 1;
      return call === 1 ? stale.promise : Promise.resolve({ providers: [preset("fresh")] });
    });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    const { result } = renderHook(() => useProviderCatalog("zh"));

    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.providers.map((p) => p.id)).toEqual(["fresh"]);

    await act(async () => {
      stale.resolve({ providers: [preset("stale")] });
      await Promise.resolve();
    });

    expect(result.current.providers.map((p) => p.id)).toEqual(["fresh"]);
  });

  it("exposes a retryable error when a silent refresh supersedes the first load and fails", async () => {
    vi.spyOn(API, "getProviders")
      .mockReturnValueOnce(createDeferred<{ providers: ProviderInfo[] }>().promise)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ providers: [preset("fresh")] });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    const { result } = renderHook(() => useProviderCatalog("zh"));
    await act(async () => { await result.current.refresh(); });
    expect(result.current.error).toBe("offline");
    expect(result.current.loading).toBe(false);
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.providers).toEqual([preset("fresh")]));
    expect(result.current.error).toBeNull();
  });

  it("keeps the previous catalog when a silent language refetch fails", async () => {
    let failing = false;
    vi.spyOn(API, "getProviders").mockImplementation(() =>
      failing ? Promise.reject(new Error("network down")) : Promise.resolve({ providers: [preset("a")] }),
    );
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    const { result, rerender } = renderHook(({ lang }) => useProviderCatalog(lang), {
      initialProps: { lang: "zh" },
    });
    await waitFor(() => expect(result.current.providers.map((p) => p.id)).toEqual(["a"]));

    vi.mocked(API.getProviders).mockClear();
    failing = true;
    await act(async () => {
      rerender({ lang: "en" });
      await Promise.resolve();
    });

    expect(API.getProviders).toHaveBeenCalledTimes(1);
    expect(result.current.error).toBeNull();
    expect(result.current.providers.map((p) => p.id)).toEqual(["a"]);
  });

  it("keeps loading true when a silent refresh supersedes the initial load", async () => {
    const first = createDeferred<{ providers: ProviderInfo[] }>();
    const second = createDeferred<{ providers: ProviderInfo[] }>();
    let call = 0;
    vi.spyOn(API, "getProviders").mockImplementation(() => {
      call += 1;
      return call === 1 ? first.promise : second.promise;
    });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    const { result } = renderHook(() => useProviderCatalog("zh"));
    expect(result.current.loading).toBe(true);

    let refreshPromise!: Promise<CatalogRefreshResult>;
    act(() => {
      refreshPromise = result.current.refresh();
    });
    await act(async () => {
      first.reject(new DOMException("aborted", "AbortError"));
      await Promise.resolve();
    });

    expect(result.current.loading).toBe(true);

    await act(async () => {
      second.resolve({ providers: [preset("fresh")] });
      expect(await refreshPromise).toEqual({ status: "ok", customProviders: [] });
    });

    expect(result.current.loading).toBe(false);
    expect(result.current.providers.map((p) => p.id)).toEqual(["fresh"]);
  });
});
