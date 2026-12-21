import { getCustomProviderModels, getProviderModels } from "./provider-models";

// Share concurrent reads only. After writes a forced read supersedes even a pending request.
function sharedRead<T>(request: () => Promise<T>) {
  const pending = new Map<string, Promise<T>>();
  return (language: string, fresh = false) => {
    const current = pending.get(language);
    if (!fresh && current) return current;
    const next = request().finally(() => {
      if (pending.get(language) === next) pending.delete(language);
    });
    pending.set(language, next);
    return next;
  };
}

export const readProviders = sharedRead(getProviderModels);
export const readCustomProviders = sharedRead(getCustomProviderModels);
