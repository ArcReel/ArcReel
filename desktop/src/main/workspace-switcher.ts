import { WebContentsView, type BrowserWindow } from "electron";
import { join } from "node:path";
import { getChromeInsets } from "./window-state";
import { WORKSPACE_MENU, WORKSPACE_VERSION } from "../shared/ipc-channels";

// Keep the escape hatch in a separate renderer, even during a stalled navigation.
export function attachWorkspaceSwitcher(
  window: BrowserWindow,
  label: string,
  showMenu: () => void,
) {
  const view = new WebContentsView({
    webPreferences: {
      preload: join(import.meta.dirname, "../preload/workspace.cjs"),
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
    },
  });
  const { left, height } = getChromeInsets(process.platform);
  const bounds = {
    x: left || 12,
    y: (height - 30) / 2,
    width: 132,
    height: 30,
  };
  view.setBackgroundColor("#00000000");
  view.setBounds(bounds);
  window.contentView.addChildView(view);
  const contents = view.webContents;
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
  contents.on("will-navigate", (event) => event.preventDefault());
  contents.ipc.on(WORKSPACE_MENU, showMenu);
  let legacyVersion: string | undefined;
  contents.on("did-finish-load", () =>
    contents.send(WORKSPACE_VERSION, legacyVersion),
  );
  void contents
    .loadFile(join(import.meta.dirname, "../renderer/workspace.html"), {
      query: { label },
    })
    .catch(console.error);
  window.once("closed", () => {
    if (!contents.isDestroyed()) contents.close();
  });

  // Reserve space in the existing header, without touching native caption buttons.
  window.webContents.on("dom-ready", () => {
    const zoom = window.webContents.getZoomFactor();
    const gutter = (bounds.x + bounds.width + 12) / zoom;
    void window.webContents
      .insertCSS(
        `
      header[data-desktop-drag] { padding-left: ${gutter}px !important; }
      body:not(:has(#app-root, #remote-error, [data-desktop-drag])) {
        padding-top: ${height / zoom}px !important;
      }
      body:not(:has(#app-root, #remote-error, [data-desktop-drag]))::before {
        content: ""; position: fixed; inset: 0 0 auto ${gutter}px;
        height: ${height / zoom}px; app-region: drag;
      }
      [data-desktop-drag]::before, body > header:empty::before {
        content: ""; position: fixed;
        left: ${bounds.x / zoom}px; top: ${bounds.y / zoom}px;
        width: ${bounds.width / zoom}px; height: ${bounds.height / zoom}px;
        app-region: no-drag;
      }
    `,
        { cssOrigin: "user" },
      )
      .catch(console.error);
  });
  return (version?: string) => {
    legacyVersion = version;
    if (!contents.isLoading()) contents.send(WORKSPACE_VERSION, version);
  };
}
