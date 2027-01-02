import {
  createRetryGate,
  maintenance,
  retryButtonLabel,
} from "./maintenance";
import {
  probeErrors,
  type StatusBridge,
  type StatusSnapshot,
} from "../shared/desktop-bridge";
declare global {
  interface Window {
    __arcreelDesktopInternal: StatusBridge;
  }
}
const api = window.__arcreelDesktopInternal;
const zh = navigator.language.startsWith("zh");
document.documentElement.lang = zh ? "zh" : "en";
const text = (cn: string, en: string) => (zh ? cn : en);
const el = (selector: string) => document.querySelector<HTMLElement>(selector)!;
const stages = {
  boot: text("正在启动本地服务", "Starting local services"),
  importing: text("正在准备运行环境", "Preparing the environment"),
  migrating: text("正在加载工作空间", "Loading your workspace"),
  starting_workers: text("即将进入工作台", "Almost ready"),
  ready: text("正在打开工作台", "Opening your workspace"),
  error: text("正在检查本地服务", "Checking local services"),
};
el("#folder-label").textContent = text("当前数据目录", "Current data folder");
el("#details").textContent = text("查看技术详情", "Technical details");
function expandDetails(open: boolean) {
  el("#details").setAttribute("aria-expanded", String(open));
  el("#technical").hidden = !open;
}
el("#details").onclick = () => expandDetails(!!el("#technical").hidden);
const retryLabel = text("重新启动", "Restart");
const retryButton = document.querySelector<HTMLButtonElement>("#retry")!;
const retryGate = createRetryGate();
let retryTimer: ReturnType<typeof setTimeout> | undefined;
function clearRetryTimer() {
  if (retryTimer !== undefined) {
    clearTimeout(retryTimer);
    retryTimer = undefined;
  }
}
function syncRetryButton() {
  clearRetryTimer();
  const remaining = retryGate.remainingMs();
  retryButton.disabled = retryGate.disabled();
  retryButton.textContent = retryButtonLabel(retryLabel, remaining);
  if (remaining > 0) {
    retryTimer = setTimeout(syncRetryButton, Math.min(250, remaining));
  }
}
retryButton.textContent = retryLabel;
el("#installer").textContent = text("下载安装包", "Download Installer");
el("#logs").textContent = text("打开日志目录", "Open Logs");
const copy = text("复制诊断信息", "Copy Diagnostics");
el("#copy").textContent = copy;
retryButton.onclick = async () => {
  if (!retryGate.begin()) return;
  syncRetryButton();
  try {
    await api.retry();
  } catch {
    retryGate.settle();
    syncRetryButton();
  }
};
el("#logs").onclick = () => api.openLogsDir();
el("#copy").onclick = async () => {
  await api.copyDiagnostics();
  el("#copy").textContent = text("已复制", "Copied");
  setTimeout(() => {
    el("#copy").textContent = copy;
  }, 1600);
};
el("#choose-folder").textContent = text(
  "选择其他目录",
  "Choose Another Folder",
);
el("#reset-folder").textContent = text("恢复默认目录", "Reset to Default");
async function recover(action: "choose" | "reset") {
  const buttons =
    document.querySelectorAll<HTMLButtonElement>("#recovery button");
  buttons.forEach((button) => (button.disabled = true));
  el("#folder-error").textContent = "";
  try {
    await api.recoverDataDir(action);
  } catch {
    el("#folder-error").textContent = text(
      "无法使用此目录，请检查写入权限或选择其他目录。",
      "Could not use this folder. Check write permissions or choose another folder.",
    );
  } finally {
    buttons.forEach((button) => (button.disabled = false));
    syncRetryButton();
  }
}
el("#choose-folder").onclick = () => recover("choose");
el("#reset-folder").onclick = () => recover("reset");
const input = document.querySelector("input")!;
const form = document.querySelector("form")!;
el("#remote-title").textContent = text(
  "无法连接到远程工作区",
  "Cannot connect to remote workspace",
);
el("#local").textContent = text("切换回本机模式", "Switch to Local");
el("#local").onclick = () => api.switchToLocal();
el("#edit").textContent = text("修改地址", "Edit Address");
el("#edit").onclick = () => {
  form.hidden = !form.hidden;
  if (!form.hidden) input.select();
};
input.ariaLabel = text("工作区地址", "Workspace address");
el("#save").textContent = text("保存并连接", "Save and connect");
const retry = text("重试连接", "Retry");
el("#reconnect").textContent = retry;
async function reconnect(action: () => Promise<void>) {
  const controls =
    document.querySelectorAll<HTMLButtonElement>("#reconnect, #save");
  controls.forEach((button) => (button.disabled = true));
  el("#reconnect").textContent = text("连接中…", "Connecting…");
  try {
    await action();
  } catch {
    el("#cause").textContent = text(
      "无法保存，请检查地址是否有效或已存在。",
      "Could not save. Check for an invalid or duplicate address.",
    );
  } finally {
    controls.forEach((button) => (button.disabled = false));
    el("#reconnect").textContent = retry;
  }
}
el("#reconnect").onclick = () => reconnect(() => api.retry());
form.onsubmit = (event) => {
  event.preventDefault();
  void reconnect(() => api.updateRemoteUrl(input.value));
};
function render(state: StatusSnapshot) {
  if ("mode" in state) {
    el("#boot").hidden = true;
    el("#maintenance").hidden = true;
    el("#remote-error").hidden = false;
    el("#workspace").textContent = state.label;
    el("#address").textContent = input.value = state.baseUrl;
    const cause =
      state.error === probeErrors.timeout
        ? text("连接超时，请稍后重试。", probeErrors.timeout)
        : state.error === probeErrors.server
          ? text("此地址没有返回有效的 ArcReel 服务响应。", probeErrors.server)
          : text(
              "请检查地址和网络，并确认远程服务已启动。",
              probeErrors.unreachable,
            );
    el("#cause").textContent =
      cause + (state.error.startsWith("ERR_") ? " (" + state.error + ")" : "");
    return;
  }
  el("#remote-error").hidden = true;
  const failed = state.state === "maintenance";
  el("#maintenance").hidden = !failed;
  el("#boot").hidden = failed;
  el("#stage").textContent =
    state.state === "retrying"
      ? text("正在重新启动本地服务", "Restarting local services")
      : stages[state.stage ?? "boot"];
  if (!failed) {
    clearRetryTimer();
    if (state.state === "ready") retryGate.reset();
    return;
  }
  retryGate.settle();
  syncRetryButton();
  const info = maintenance(state, zh);
  el("#failure-title").textContent = info.title;
  el("#reason").textContent = info.reason;
  el("#data-folder").hidden = !info.path;
  el("#folder-path").textContent = info.path ?? "";
  el("#reassure").textContent = info.hint;
  el("#choose-folder").hidden = !info.choose;
  el("#reset-folder").hidden = !info.reset;
  el("#retry").hidden = !info.retry;
  el("#installer").hidden = !info.installer;
  el("#retry").classList.toggle("primary", !info.choose);
  el("#folder-error").textContent = "";
  expandDetails(false);
  el("#technical").textContent = state.tail?.join("\n") ?? "";
}
api.onBootState(render);
void api.getBootState().then(render);
