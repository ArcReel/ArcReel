import { getCustomProviderModels, getProviderList } from "./provider-models";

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

export const readProviderList = sharedRead(getProviderList);
export const readProviders = async (language: string, fresh = false) =>
  (await readProviderList(language, fresh)).providers;
export const readCustomProviders = sharedRead(getCustomProviderModels);
