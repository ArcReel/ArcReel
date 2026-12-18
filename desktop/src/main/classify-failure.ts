type Kind = "persistent" | "transient" | "unknown";
const causes: [RegExp, Kind, string, string][] = [
  [
    /Data directory:/i,
    "persistent",
    "无法写入数据目录。请检查路径是否指向文件夹，并确认有写入权限。",
    "Cannot write to the data folder. Check that it is a directory and you have write permission.",
  ],
  [
    /provider 密钥|provider.secret|assert_no_provider|API_KEY|供应商密钥/i,
    "persistent",
    "检测到冲突的模型密钥。请检查环境配置。",
    "A provider key conflicts with local configuration. Check the environment.",
  ],
  [
    /ModuleNotFoundError|ImportError|no module named|missing runtime|invalid runtime|runtime-manifest|ENOENT/i,
    "persistent",
    "运行时文件缺失或不兼容。请重新安装应用。",
    "Runtime files are missing or incompatible. Reinstall ArcReel.",
  ],
  [
    /EADDRINUSE|address already in use|10048/i,
    "transient",
    "本机端口被占用，请稍后重试。",
    "The local port is busy. Try again shortly.",
  ],
  [
    /database (?:table )?is locked|sqlite_busy/i,
    "transient",
    "数据库正被使用，请关闭其他实例后重试。",
    "The database is locked. Close other instances and retry.",
  ],
  [
    /stall timeout|ETIMEDOUT|EAGAIN/i,
    "transient",
    "引擎长时间没有响应，请重试。",
    "The engine stopped responding. Please retry.",
  ],
  [
    /spawn|EACCES|EPERM/i,
    "persistent",
    "无法启动运行时。请检查执行权限。",
    "Cannot launch the runtime. Check execution permissions.",
  ],
];
export function classifyFailure(message: string) {
  const [, kind, zh, en] = causes.find(([pattern]) =>
    pattern.test(message),
  ) ?? [
    null,
    "unknown" as const,
    "引擎意外停止。请重试或查看日志。",
    "The engine stopped unexpectedly. Retry or inspect the logs.",
  ];
  return { kind, retry: kind === "transient", conclusion: { zh, en } };
}
