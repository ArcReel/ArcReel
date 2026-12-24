import { ipcRenderer } from "electron";
import { WORKSPACE_MENU, WORKSPACE_VERSION } from "../shared/ipc-channels";

window.addEventListener("DOMContentLoaded", () => {
  const zh = navigator.language.startsWith("zh");
  const label = new URLSearchParams(location.search).get("label");
  const button = document.querySelector("button")!;
  const name = button.querySelector("span")!;
  const title = (zh ? "远程工作区 · " : "Remote workspace · ") + label;
  const shortcut = process.platform === "darwin" ? "⌘⇧L" : "Ctrl+Shift+L";
  document.documentElement.lang = zh ? "zh" : "en";
  function render(_: unknown, version?: string) {
    const prefix = version ? (zh ? "旧版" : "Legacy") : zh ? "远程" : "Remote";
    button.classList.toggle("legacy", !!version);
    name.textContent = prefix + " · " + label;
    button.title = [
      title,
      version &&
        (zh
          ? `版本 ${version} 早于 1.0.0，部分桌面功能可能不可用。`
          : `Version ${version} predates 1.0.0. Some desktop features may be unavailable.`),
      (zh ? "切回本机 " : "Switch to local ") + shortcut,
    ]
      .filter(Boolean)
      .join("\n");
    button.setAttribute("aria-label", button.title);
  }
  render(null);
  ipcRenderer.on(WORKSPACE_VERSION, render);
  button.onclick = () => ipcRenderer.send(WORKSPACE_MENU);
});
