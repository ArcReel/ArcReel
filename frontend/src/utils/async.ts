type VoidPromiseOptions = {
  onError?: (err: unknown) => void;
};

export function voidPromise<Args extends unknown[]>(
  fn: (...args: Args) => Promise<unknown>,
  opts?: VoidPromiseOptions,
): (...args: Args) => void {
  return (...args) => {
    fn(...args).catch((err: unknown) => {
      if (opts?.onError) opts.onError(err);
      else console.error(err);
    });
  };
}

export function voidCall<T>(
  promise: Promise<T>,
  onError: (err: unknown) => void = console.error,
): void {
  promise.catch(onError);
}

export function errMsg(e: unknown, fallback?: string): string {
  if (e instanceof Error) return e.message;
  return fallback ?? String(e);
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

export function reportNonAbortError(scope: string, error: unknown, signal?: AbortSignal): void {
  if (signal?.aborted || isAbortError(error)) return;
  console.warn(`[${scope}]`, error);
}

export function fallbackOnNonAbort<T>(
  scope: string,
  fallback: T,
  signal?: AbortSignal,
): (error: unknown) => T {
  return (error) => {
    reportNonAbortError(scope, error, signal);
    return fallback;
  };
}
