let unsavedChangesProbe: (() => boolean) | null = null;

export function registerUnsavedChangesProbe(probe: () => boolean): () => void {
  unsavedChangesProbe = probe;
  return () => {
    if (unsavedChangesProbe === probe) {
      unsavedChangesProbe = null;
    }
  };
}

export function hasRegisteredUnsavedChanges(): boolean {
  if (unsavedChangesProbe) {
    return unsavedChangesProbe();
  }
  if (typeof window === "undefined") return false;
  const probe = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(probe);
  return probe.defaultPrevented;
}
