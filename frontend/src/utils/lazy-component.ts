import { createElement, lazy, useState, type ComponentType, type LazyExoticComponent } from "react";
import { tryParseJson } from "./json";
import { safeSessionStorageGet, safeSessionStorageRemove, safeSessionStorageSet } from "./storage";

const RELOAD_MARK = "arcreel:lazy-chunk-reload";

function reloadedChunks(): Set<string> {
  const raw = safeSessionStorageGet(RELOAD_MARK);
  if (!raw) return new Set();
  const parsed = tryParseJson(raw);
  if (!parsed.ok || !Array.isArray(parsed.value)) return new Set();
  return new Set(parsed.value.filter((item): item is string => typeof item === "string"));
}

function markReloaded(name: string, reloaded: boolean): boolean {
  const chunks = reloadedChunks();
  if (reloaded) chunks.add(name);
  else chunks.delete(name);
  if (chunks.size > 0) return safeSessionStorageSet(RELOAD_MARK, JSON.stringify([...chunks]));
  return safeSessionStorageRemove(RELOAD_MARK);
}

const RELOAD_BLOCKED_AFTER_MS = 3000;

interface LazyNamedOptions {
  /** 同名导出（如 default）需要各自的刷新保护。 */
  reloadKey?: string;
  reload?: () => void;
  reloadBlockedAfterMs?: number;
}

/**
 * 发起整页刷新并判断它是否真的会发生。
 *
 * 有未保存修改时离开拦截会在 `beforeunload` 里 preventDefault，浏览器弹出离开确认，
 * 用户可以选择留下，刷新就不会发生。这里在刷新前最后注册一个 `beforeunload` 监听：
 * 事件未被拦下说明页面正在离开，返回 true；被拦下或事件未触发时等待一段时间，
 * 页面仍在则返回 false。确认框会阻塞主线程，计时器在用户作答之后才会到期。
 */
async function reloadAndConfirm(reload: () => void, blockedAfterMs: number): Promise<boolean> {
  let unloading = false;
  const onBeforeUnload = (event: BeforeUnloadEvent) => {
    unloading = !event.defaultPrevented;
  };
  window.addEventListener("beforeunload", onBeforeUnload);
  try {
    reload();
    await new Promise((resolve) => setTimeout(resolve, blockedAfterMs));
    return unloading;
  } finally {
    window.removeEventListener("beforeunload", onBeforeUnload);
  }
}

export function lazyNamed<K extends string, P extends object>(
  load: () => Promise<Record<K, ComponentType<P>>>,
  name: K,
  { reloadKey = name, reload = () => window.location.reload(), reloadBlockedAfterMs = RELOAD_BLOCKED_AFTER_MS }: LazyNamedOptions = {},
): LazyExoticComponent<ComponentType<P>> & { preload: () => void } {
  let pending: Promise<Record<K, ComponentType<P>>> | null = null;
  let resolved: ComponentType<P> | null = null;
  const loadOnce = () =>
    (pending ??= load().then((mod) => {
      resolved = mod[name];
      markReloaded(reloadKey, false);
      return mod;
    }, (err: unknown) => {
      pending = null;
      throw err;
    }));
  const Lazy = lazy<ComponentType<P>>(async () => {
    try {
      const mod = await loadOnce();
      return { default: mod[name] };
    } catch (err) {
      if (reloadedChunks().has(reloadKey)) throw err;
      if (!markReloaded(reloadKey, true)) throw err;
      if (await reloadAndConfirm(reload, reloadBlockedAfterMs)) {
        return new Promise<never>(() => {});
      }
      markReloaded(reloadKey, false);
      throw err;
    }
  });
  function Preloadable(props: P) {
    // 首次挂载直接使用已预取的组件，挂载后固定类型，避免重置编辑状态。
    const [Component] = useState<ComponentType<P>>(() => resolved ?? Lazy);
    return createElement(Component, props);
  }
  return Object.assign(Preloadable, {
    preload: () => {
      loadOnce().catch((err: unknown) => {
        console.debug(`[lazy] preload ${reloadKey} failed`, err);
      });
    },
  }) as LazyExoticComponent<ComponentType<P>> & { preload: () => void };
}

export function preloadOnIdle(preload: () => void) {
  if (typeof window.requestIdleCallback === "function") {
    const id = window.requestIdleCallback(preload);
    return () => window.cancelIdleCallback(id);
  }
  const id = window.setTimeout(preload, 150);
  return () => window.clearTimeout(id);
}
