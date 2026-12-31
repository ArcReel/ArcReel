const subscribers = new Set<(now: number) => void>();
let timer: ReturnType<typeof setInterval> | undefined;

function tick() {
  const now = Date.now();
  for (const update of subscribers) update(now);
}

function syncClock() {
  clearInterval(timer);
  if (!document.hidden && subscribers.size) {
    tick();
    timer = setInterval(tick, 1000);
  }
}

export function formatElapsed(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}m ${String(seconds % 60).padStart(2, "0")}s` : `${seconds}s`;
}

export function bindLiveElapsed(startedAtMs: number | null, format = formatElapsed) {
  return (node: HTMLElement | null) => {
    if (!node || startedAtMs === null) return;
    const update = (now: number) => {
      const seconds = Math.floor((now - startedAtMs) / 1000);
      const value = seconds < 1 ? "" : format(seconds);
      if (node.textContent !== value) node.textContent = value;
    };
    subscribers.add(update);
    if (subscribers.size === 1) {
      document.addEventListener("visibilitychange", syncClock);
      syncClock();
    } else {
      update(Date.now());
    }
    return () => {
      subscribers.delete(update);
      if (!subscribers.size) {
        clearInterval(timer);
        document.removeEventListener("visibilitychange", syncClock);
      }
    };
  };
}
