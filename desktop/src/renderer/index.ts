import type {
  StatusBridge,
  BootStatusSnapshot,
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
  boot: text("正在启动引擎", "Starting the engine"),
  importing: text("正在加载运行时", "Loading the runtime"),
  migrating: text("正在准备数据目录", "Preparing the data folder"),
  starting_workers: text("正在启动服务", "Starting services"),
  ready: text("正在打开工作台", "Opening the workspace"),
  error: text("正在检查引擎", "Checking the engine"),
};
el("h2").textContent = text("引擎未能启动", "The engine couldn’t start");
el("summary").textContent = text("查看诊断详情", "View diagnostic details");
el("#retry").textContent = text("重试启动", "Retry");
el("#logs").textContent = text("打开日志目录", "Open Logs");
const copy = text("复制诊断信息", "Copy Diagnostics");
el("#copy").textContent = copy;
el("#retry").onclick = () => api.retry();
el("#logs").onclick = () => api.openLogsDir();
el("#copy").onclick = async () => {
  await api.copyDiagnostics();
  el("#copy").textContent = text("已复制", "Copied");
  setTimeout(() => {
    el("#copy").textContent = copy;
  }, 1600);
};
function render(state: BootStatusSnapshot) {
  const failed = state.state === "maintenance";
  el("#maintenance").hidden = !failed;
  el("#boot").hidden = failed;
  el("#stage").textContent =
    state.state === "retrying"
      ? text("正在重新启动", "Restarting the engine")
      : stages[state.stage ?? "boot"];
  el("p").textContent = state.conclusion?.[zh ? "zh" : "en"] ?? "";
  el("pre").textContent = state.tail?.join("\n") ?? "";
}
api.onBootState(render);
void api.getBootState().then(render);
