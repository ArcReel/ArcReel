import { getDesktopHost } from "@/desktop/host";
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

export function triggerBrowserDownload(url: string, filename?: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  if (filename !== undefined) anchor.download = filename;
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

export function onFileDownloaded(notify: (path: string, reveal: () => void) => void) {
  const host = getDesktopHost();
  if (!host?.capabilities.revealFile) return;
  return host.fs.onDownloadComplete?.(path => notify(path, () => { void host.fs.revealInFileManager(path); }));
}
