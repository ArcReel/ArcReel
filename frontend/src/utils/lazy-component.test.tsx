import { Component, Suspense, type ReactNode } from "react";
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import { lazyNamed } from "./lazy-component";

function Greeting({ name }: { name: string }) {
  return <p>hello {name}</p>;
}

class CatchError extends Component<{ children: ReactNode }, { message: string | null }> {
  state = { message: null as string | null };
  static getDerivedStateFromError(err: unknown) {
    return { message: err instanceof Error ? err.message : String(err) };
  }
  render() {
    return this.state.message === null ? this.props.children : <p role="alert">{this.state.message}</p>;
  }
}

function unloadingReload() {
  return vi.fn(() => {
    window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
  });
}

function renderLazy(node: ReactNode) {
  return render(
    <CatchError>
      <Suspense fallback={<p>loading</p>}>{node}</Suspense>
    </CatchError>,
  );
}

async function renderResolved(node: ReactNode) {
  const view = renderLazy(node);
  await act(async () => {});
  return view;
}

describe("lazyNamed", () => {
  afterEach(() => {
    vi.useRealTimers();
    sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders the named export once its module arrives", async () => {
    const chunk = createDeferred<{ Greeting: typeof Greeting; other: number }>();
    const LazyGreeting = lazyNamed(() => chunk.promise, "Greeting");

    renderLazy(<LazyGreeting name="arc" />);

    expect(screen.getByText("loading")).toBeInTheDocument();
    await act(async () => chunk.resolve({ Greeting, other: 1 }));
    expect(screen.getByText("hello arc")).toBeInTheDocument();
  });

  it("reloads the page once and keeps the fallback while the page unloads", async () => {
    vi.useFakeTimers();
    const reload = unloadingReload();
    const load = vi.fn().mockRejectedValue(new Error("chunk 404"));
    const LazyGreeting = lazyNamed<"Greeting", { name: string }>(load, "Greeting", {
      reload,
      reloadBlockedAfterMs: 10,
    });

    await renderResolved(<LazyGreeting name="arc" />);

    expect(reload).toHaveBeenCalledOnce();
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(screen.getByText("loading")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("surfaces the error and clears the mark when a leave prompt keeps the page", async () => {
    vi.useFakeTimers();
    const keepPage = (event: Event) => event.preventDefault();
    window.addEventListener("beforeunload", keepPage);
    try {
      const reload = unloadingReload();
      const LazyGreeting = lazyNamed<"Greeting", { name: string }>(
        () => Promise.reject(new Error("chunk 404")),
        "Greeting",
        { reload, reloadBlockedAfterMs: 10 },
      );
      vi.spyOn(console, "error").mockImplementation(() => {});

      await renderResolved(<LazyGreeting name="arc" />);
      expect(screen.getByText("loading")).toBeInTheDocument();
      await act(() => vi.advanceTimersByTimeAsync(10));

      expect(screen.getByRole("alert")).toHaveTextContent("chunk 404");
      expect(reload).toHaveBeenCalledTimes(1);
      expect(sessionStorage.getItem("arcreel:lazy-chunk-reload")).toBeNull();
    } finally {
      window.removeEventListener("beforeunload", keepPage);
    }
  });

  it("surfaces the error instead of reloading again after a reload in the same session", async () => {
    const reload = unloadingReload();
    await failOnceAndReload(reload);

    const LazyGreeting = lazyNamed<"Greeting", { name: string }>(
      () => Promise.reject(new Error("chunk still 404")),
      "Greeting",
      { reload },
    );
    vi.spyOn(console, "error").mockImplementation(() => {});
    await renderResolved(<LazyGreeting name="arc" />);

    expect(screen.getByRole("alert")).toHaveTextContent("chunk still 404");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  async function failOnceAndReload(reload: ReturnType<typeof unloadingReload>) {
    vi.useFakeTimers();
    try {
      const calls = reload.mock.calls.length;
      const Broken = lazyNamed<"Greeting", { name: string }>(() => Promise.reject(new Error("chunk 404")), "Greeting", {
        reload,
      });
      const { unmount } = await renderResolved(<Broken name="arc" />);
      expect(reload).toHaveBeenCalledTimes(calls + 1);
      await act(() => vi.runOnlyPendingTimersAsync());
      unmount();
    } finally {
      vi.useRealTimers();
    }
  }

  it("allows another reload once the chunk that failed loads successfully", async () => {
    const reload = unloadingReload();
    await failOnceAndReload(reload);

    const Ok = lazyNamed(async () => ({ Greeting }), "Greeting", { reload });
    const { unmount } = await renderResolved(<Ok name="ok" />);
    expect(screen.getByText("hello ok")).toBeInTheDocument();
    unmount();

    await failOnceAndReload(reload);
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it("keeps the reload guard when only a different chunk loads", async () => {
    const reload = unloadingReload();
    await failOnceAndReload(reload);

    const Farewell = ({ name }: { name: string }) => <p>bye {name}</p>;
    const Other = lazyNamed(async () => ({ Farewell }), "Farewell", { reload });
    const { unmount } = await renderResolved(<Other name="ok" />);
    expect(screen.getByText("bye ok")).toBeInTheDocument();
    unmount();

    const StillBroken = lazyNamed<"Greeting", { name: string }>(
      () => Promise.reject(new Error("chunk still 404")),
      "Greeting",
      { reload },
    );
    vi.spyOn(console, "error").mockImplementation(() => {});
    await renderResolved(<StillBroken name="arc" />);

    expect(screen.getByRole("alert")).toHaveTextContent("chunk still 404");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("surfaces the error without reloading when sessionStorage cannot persist the retry mark", async () => {
    const reload = unloadingReload();
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("quota exceeded", "QuotaExceededError");
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    const Broken = lazyNamed<"Greeting", { name: string }>(
      () => Promise.reject(new Error("chunk 404")),
      "Greeting",
      { reload },
    );

    await renderResolved(<Broken name="arc" />);

    expect(screen.getByRole("alert")).toHaveTextContent("chunk 404");
    expect(reload).not.toHaveBeenCalled();
  });

  it("renders a preloaded module without rendering the Suspense fallback", async () => {
    const module = Promise.resolve({ Greeting });
    const LazyGreeting = lazyNamed(() => module, "Greeting");
    const Fallback = vi.fn(() => <p>loading</p>);

    LazyGreeting.preload();
    await module;
    render(<Suspense fallback={<Fallback />}><LazyGreeting name="arc" /></Suspense>);

    expect(Fallback).not.toHaveBeenCalled();
    expect(screen.getByText("hello arc")).toBeVisible();
  });

  it("shares one request between preload and render", async () => {
    const load = vi.fn(async () => ({ Greeting }));
    const LazyGreeting = lazyNamed(load, "Greeting");

    LazyGreeting.preload();
    await renderResolved(<LazyGreeting name="arc" />);

    expect(screen.getByText("hello arc")).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(1);
  });
});
