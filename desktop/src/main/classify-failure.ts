type Kind = "persistent" | "transient" | "unknown";
type Cause =
  | "data_dir"
  | "provider_secret"
  | "missing_runtime"
  | "port_in_use"
  | "db_locked"
  | "stall_timeout"
  | "blocked_spawn";
const causes: [RegExp, Cause, Kind, string, string][] = [
  [
    /Data directory:/i,
    "data_dir",
    "persistent",
    "无法写入本地数据目录，请确认该文件夹具备写入权限与足够空间。",
    "Cannot write to the local data folder. Confirm the path is a writable folder with free disk space.",
  ],
  [
    /provider 密钥|provider.secret|assert_no_provider|API_KEY|供应商密钥/i,
    "provider_secret",
    "persistent",
    "系统环境变量中存在冲突的模型 API 密钥，请清理后重新启动。",
    "A conflicting model API key was found in the environment. Clear it and restart.",
  ],
  [
    /ModuleNotFoundError|ImportError|no module named|missing runtime|invalid runtime|runtime-manifest|ENOENT/i,
    "missing_runtime",
    "persistent",
    "应用核心文件不完整，可能被安全软件误拦或安装未完成。重新安装 ArcReel 通常即可恢复。",
    "Core app files are missing or damaged. Reinstalling ArcReel usually resolves this.",
  ],
  [
    /EADDRINUSE|address already in use|10048/i,
    "port_in_use",
    "transient",
    "本地通信端口暂时被其他程序占用，点击「重新启动」将自动切换新端口。",
    "The local port is currently in use. Click Restart to switch to an available port.",
  ],
  [
    /database (?:table )?is locked|sqlite_busy/i,
    "db_locked",
    "transient",
    "工作空间正被另一个 ArcReel 进程占用，请先关闭其他窗口后再重试。",
    "Your workspace is in use by another ArcReel process. Close other windows and try again.",
  ],
  [
    /stall timeout|ETIMEDOUT|EAGAIN/i,
    "stall_timeout",
    "transient",
    "本地服务响应超时（首次安装或安全软件扫描时可能较慢），点击「重新启动」再试一次。",
    "Local services took too long to respond. Click Restart to try again.",
  ],
  [
    /spawn|EACCES|EPERM/i,
    "blocked_spawn",
    "persistent",
    "本地服务被系统或安全软件阻止运行。将其加入信任名单后重试，或重新安装应用。",
    "Local services were blocked from running. Allow ArcReel in your security settings or reinstall.",
  ],
];
export function classifyFailure(message: string) {
  const [, cause, kind, zh, en] = causes.find(([pattern]) =>
    pattern.test(message),
  ) ?? [
    null,
    "unknown" as const,
    "unknown" as const,
    "ArcReel 本地服务意外退出。可先点击「重新启动」；如反复出现，请复制诊断信息提交反馈。",
    "ArcReel stopped unexpectedly. Try clicking Restart, or copy diagnostics to share with support.",
  ];
  // Only allow listed codes and operations out of local diagnostics.
  const errno = message.match(
    /\b(EPERM|EACCES|ENOENT|ENOTDIR|EISDIR|ENOSPC|EROFS|EEXIST|EBUSY|EMFILE|ENFILE|EINVAL|ENAMETOOLONG|EIO|EADDRINUSE|ETIMEDOUT|EAGAIN)\b/,
  )?.[1];
  const syscall = message.match(/, (mkdir|stat|open|unlink)\b/)?.[1];
  const op =
    cause === "data_dir"
      ? syscall === "mkdir"
        ? "mkdir"
        : "probe"
      : /\bspawn\b/i.test(message)
        ? "spawn"
        : syscall;
  return {
    cause,
    kind,
    errno,
    op,
    retry: kind === "transient",
    conclusion: { zh, en },
  };
}
