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
  boot: text("正在启动本地服务", "Starting local services"),
  importing: text("正在准备运行环境", "Preparing the environment"),
  migrating: text("正在加载工作空间", "Loading your workspace"),
  starting_workers: text("即将进入工作台", "Almost ready"),
  ready: text("正在打开工作台", "Opening your workspace"),
  error: text("正在检查本地服务", "Checking local services"),
};
el("h2").textContent = text("ArcReel 暂时无法启动", "ArcReel couldn’t start");
el("#reassure").textContent = text(
  "你的项目和本地数据均不受影响。",
  "Your projects and local data are safe.",
);
el("summary").textContent = text("查看技术详情", "Technical details");
el("#retry").textContent = text("重新启动", "Restart");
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
      ? text("正在重新启动本地服务", "Restarting local services")
      : stages[state.stage ?? "boot"];
  el("p").textContent = state.conclusion?.[zh ? "zh" : "en"] ?? "";
  el("pre").textContent = state.tail?.join("\n") ?? "";
}
api.onBootState(render);
void api.getBootState().then(render);
