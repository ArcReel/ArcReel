import type { BootStage } from "../shared/desktop-bridge";

type Kind = "persistent" | "transient" | "unknown";
type Cause =
  | "data_dir"
  | "provider_secret"
  | "missing_runtime"
  | "missing_module"
  | "port_in_use"
  | "db_locked"
  | "db_corrupt"
  | "migration_failed"
  | "stall_timeout"
  | "blocked_spawn";
const causes: [RegExp, Cause, Kind, string, string][] = [
  [
    /Data directory:|readonly database|attempt to write a readonly database/i,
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
    /^(?:ModuleNotFoundError|ImportError)\b|no module named/im,
    "missing_module",
    "persistent",
    "内置 Python 无法加载所需模块。请下载安装包，退出 ArcReel 后重新安装。",
    "The bundled Python runtime could not load a required module. Download the installer, quit ArcReel and reinstall it.",
  ],
  [
    /missing runtime|invalid runtime|runtime-manifest/i,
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
    /database disk image is malformed|file is not a database|sqlite3\.DatabaseError/i,
    "db_corrupt",
    "persistent",
    "本地数据库文件已损坏或与当前版本不兼容。请先备份数据目录，再复制诊断信息联系支持。",
    "The local database file is damaged or incompatible. Back up your data folder, then copy diagnostics for support.",
  ],
  [
    /\balembic\b|migration failed|OperationalError:.*(?:no such table|no such column|duplicate column)/i,
    "migration_failed",
    "persistent",
    "本地数据库结构升级失败。请确认数据目录未被云盘同步锁定后点击「重新启动」，或复制诊断信息提交反馈。",
    "Local database schema upgrade failed. Make sure cloud sync is not locking your data folder and click Restart, or copy diagnostics to report.",
  ],
  [
    /stall timeout|ETIMEDOUT|EAGAIN/i,
    "stall_timeout",
    "transient",
    "本地服务响应超时（首次安装或安全软件扫描时可能较慢），点击「重新启动」再试一次。",
    "Local services took too long to respond. Click Restart to try again.",
  ],
  [
    /^(?:Error: )?spawn\b|EACCES|EPERM/i,
    "blocked_spawn",
    "persistent",
    "系统无法启动本地服务。请检查运行权限和安全软件的隔离记录，再点击「重新启动」。若文件缺失，请重新安装 ArcReel。",
    "The system could not start local services. Check permissions and quarantine history, then click Restart. Reinstall ArcReel if files are missing.",
  ],
];

const migrationCauses = [
  [
    /\b(?:ENOSPC|SQLITE_FULL)\b|\[(?:Errno 28|WinError 112)\]|no space left on device|database or disk is full/i,
    "disk_full",
  ],
  [
    /\b(?:PermissionError|EACCES|EPERM)\b|\[(?:Errno 13|WinError 5)\]|permission denied|access is denied/i,
    "permission_denied",
  ],
  [/unable to open database file|\bSQLITE_CANTOPEN\b/i, "db_open_failed"],
  [/\b(?:SQLITE_CORRUPT|SQLITE_NOTADB)\b/i, "db_corrupt"],
  [/\bSQLITE_LOCKED\b|database schema is locked/i, "db_locked"],
  [/\bUnsupportedDatabaseUpgradeError\b/, "unsupported_db_upgrade"],
  [/FileExistsError: 数据根布局迁移/, "data_layout_conflict"],
] as const;

export function classifyFailure(
  message: string,
  exitedBeforeBoot = false,
  stage?: BootStage,
) {
  if (exitedBeforeBoot) {
    const exception = message.match(/^(ModuleNotFoundError|ImportError):/m);
    if (!exception)
      return {
        cause: "early_exit" as const,
        kind: "unknown" as const,
        retry: false,
        conclusion: {
          zh: "内置 Python 在本地服务启动前退出。请点击「重新启动」。若问题持续，请复制诊断信息并重新安装 ArcReel。",
          en: "The bundled Python runtime exited before local services started. Click Restart. If this keeps happening, copy diagnostics and reinstall ArcReel.",
        },
      };
    message = exception[1];
  }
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
    cause === "data_dir" && /Data directory:/i.test(message)
      ? syscall === "mkdir"
        ? "mkdir"
        : "probe"
      : /\bspawn\b/i.test(message)
        ? "spawn"
        : syscall;
  const migrationCause =
    stage === "migrating"
      ? (migrationCauses.find(([pattern]) => pattern.test(message))?.[1] ??
        (cause === "unknown" ? "migration_failed" : cause))
      : cause;
  return {
    cause: migrationCause,
    kind,
    errno,
    op,
    retry: kind === "transient",
    conclusion: { zh, en },
  };
}
