import type { BootStage } from "../shared/desktop-bridge";

type Kind = "persistent" | "transient" | "unknown";
type Cause =
  | "data_dir"
  | "provider_secret"
  | "missing_runtime"
  | "dll_load_failed"
  | "missing_module"
  | "port_in_use"
  | "db_locked"
  | "db_corrupt"
  | "migration_failed"
  | "stall_timeout"
  | "blocked_spawn";

export type FailureDetail =
  | "manifest_missing"
  | "manifest_invalid"
  | "python_missing"
  | "entry_missing"
  | "dll_access_denied"
  | "dll_not_found"
  | "dll_entrypoint_not_found"
  | "dll_init_failed"
  | "dll_blocked_av"
  | "dll_bad_image"
  | "dll_paging_file"
  | "stdlib_missing"
  | "app_module_missing"
  | "module_missing"
  | "import_symbol_error"
  | "import_error"
  | "ntstatus_dll_not_found"
  | "ntstatus_dll_init_failed"
  | "ntstatus_entrypoint_not_found"
  | "ntstatus_access_denied"
  | "ntstatus_access_violation"
  | "python_init_error";

const DLL_CONCLUSION = {
  zh: "内置 Python 无法加载所需的动态库，可能被安全软件拦截或隔离。请检查安全软件的隔离记录并信任 ArcReel，再点击「重新启动」；如仍无法启动，请下载安装包重新安装。",
  en: "The bundled Python runtime could not load a required library. Security software may have blocked or quarantined it. Check quarantine records, allow ArcReel, and click Restart, or reinstall it.",
};

const MODULE_CONCLUSION = {
  zh: "内置 Python 无法加载所需模块。请下载安装包，退出 ArcReel 后重新安装。",
  en: "The bundled Python runtime could not load a required module. Download the installer, quit ArcReel and reinstall it.",
};

const causes: [RegExp, Cause, Kind, string, string][] = [
  [
    /Data directory:|readonly database/i,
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
    /\bDLL load failed\b/i,
    "dll_load_failed",
    "persistent",
    DLL_CONCLUSION.zh,
    DLL_CONCLUSION.en,
  ],
  [
    /^(?:ModuleNotFoundError|ImportError)\b|no module named/im,
    "missing_module",
    "persistent",
    MODULE_CONCLUSION.zh,
    MODULE_CONCLUSION.en,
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
    /database (?:(?:table|schema) )?is locked|sqlite_busy|\bSQLITE_LOCKED\b/i,
    "db_locked",
    "transient",
    "工作空间正被另一个 ArcReel 进程占用，请先关闭其他窗口后再重试。",
    "Your workspace is in use by another ArcReel process. Close other windows and try again.",
  ],
  [
    /database disk image is malformed|file is not a database|sqlite3\.DatabaseError|\b(?:SQLITE_CORRUPT|SQLITE_NOTADB)\b/i,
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
  [/\bUnsupportedDatabaseUpgradeError\b/, "unsupported_db_upgrade"],
  [/FileExistsError: 数据根布局迁移/, "data_layout_conflict"],
] as const;

const dllDetails: ReadonlyArray<readonly [RegExp, FailureDetail]> = [
  [
    /\[WinError 225\]|virus|potentially unwanted|包含病毒|潜在垃圾软件/i,
    "dll_blocked_av",
  ],
  [/\[WinError 5\]|access is denied|拒绝访问/i, "dll_access_denied"],
  [
    /\[WinError 126\]|specified module could not be found|找不到指定的模块/i,
    "dll_not_found",
  ],
  [
    /\[WinError 127\]|specified procedure could not be found|找不到指定的程序/i,
    "dll_entrypoint_not_found",
  ],
  [
    /\[WinError 1114\]|initialization routine failed|初始化例程失败/i,
    "dll_init_failed",
  ],
  [
    /\[WinError 193\]|not a valid Win32 application|不是有效的 Win32 应用程序/i,
    "dll_bad_image",
  ],
  [
    /\[WinError 1455\]|paging file is too small|页面文件太小/i,
    "dll_paging_file",
  ],
];

const ntstatusDetails: Readonly<Record<string, FailureDetail>> = {
  "3221225781": "ntstatus_dll_not_found",
  "-1073741515": "ntstatus_dll_not_found",
  "3221225794": "ntstatus_dll_init_failed",
  "-1073741502": "ntstatus_dll_init_failed",
  "3221225785": "ntstatus_entrypoint_not_found",
  "-1073741511": "ntstatus_entrypoint_not_found",
  "3221225506": "ntstatus_access_denied",
  "-1073741790": "ntstatus_access_denied",
  "3221225477": "ntstatus_access_violation",
  "-1073741819": "ntstatus_access_violation",
};

const BOOT_STDLIB_MODULES = new Set([
  "encodings",
  "codecs",
  "io",
  "os",
  "sys",
  "site",
  "importlib",
  "argparse",
  "asyncio",
  "json",
  "re",
  "signal",
  "socket",
  "threading",
  "collections",
  "contextlib",
  "pathlib",
  "typing",
  "ctypes",
]);

function lastImportLine(message: string): string | undefined {
  let last: string | undefined;
  for (const match of message.matchAll(/^(?:ModuleNotFoundError|ImportError):(.*)$/gm))
    last = match[0];
  return last;
}

function classifyDllDetail(line: string): FailureDetail | undefined {
  return dllDetails.find(([pattern]) => pattern.test(line))?.[1];
}

function classifyModuleDetail(line: string): FailureDetail | undefined {
  const named = line.match(/no module named ['"]?([A-Za-z0-9_.]+)/i);
  if (named) {
    const top = named[1].split(".")[0];
    if (BOOT_STDLIB_MODULES.has(top)) return "stdlib_missing";
    if (top === "server" || top === "lib") return "app_module_missing";
    return "module_missing";
  }
  if (/cannot import name\b/i.test(line)) return "import_symbol_error";
  if (/^ImportError\b/i.test(line)) return "import_error";
  return undefined;
}

function classifyImportLine(line: string) {
  if (/\bDLL load failed\b/i.test(line)) {
    return {
      cause: "dll_load_failed" as const,
      detail: classifyDllDetail(line),
      kind: "persistent" as const,
      errno: undefined,
      op: undefined,
      retry: false,
      conclusion: DLL_CONCLUSION,
    };
  }
  return {
    cause: "missing_module" as const,
    detail: classifyModuleDetail(line),
    kind: "persistent" as const,
    errno: undefined,
    op: undefined,
    retry: false,
    conclusion: MODULE_CONCLUSION,
  };
}

function classifyEarlyExitDetail(message: string): FailureDetail | undefined {
  const code = message.match(/^Sidecar exited \((-?\d+)\)/)?.[1];
  if (code && ntstatusDetails[code]) return ntstatusDetails[code];
  if (/^Fatal Python error:/m.test(message)) return "python_init_error";
  return undefined;
}

function classifyRuntimeDetail(
  message: string,
  errno?: string,
): FailureDetail | undefined {
  if (/Invalid runtime/i.test(message)) return "manifest_invalid";
  if (errno && errno !== "ENOENT") return undefined;
  if (/Missing runtime python:/i.test(message)) return "python_missing";
  if (/Missing runtime entry:/i.test(message)) return "entry_missing";
  if (/runtime-manifest\.json/i.test(message)) return "manifest_missing";
  return undefined;
}

export function classifyFailure(
  message: string,
  exitedBeforeBoot = false,
  stage?: BootStage,
) {
  const importLine = lastImportLine(message);
  if (exitedBeforeBoot) {
    if (!importLine)
      return {
        cause: "early_exit" as const,
        detail: classifyEarlyExitDetail(message),
        kind: "unknown" as const,
        errno: undefined,
        op: undefined,
        retry: false,
        conclusion: {
          zh: "内置 Python 在本地服务启动前退出。请点击「重新启动」。若问题持续，请复制诊断信息并重新安装 ArcReel。",
          en: "The bundled Python runtime exited before local services started. Click Restart. If this keeps happening, copy diagnostics and reinstall ArcReel.",
        },
      };
    return classifyImportLine(importLine);
  }
  const matchSource = importLine ?? message;
  const [, cause, kind, zh, en] = causes.find(([pattern]) =>
    pattern.test(
      pattern.source.includes("DLL load failed") ||
        pattern.source.includes("ModuleNotFoundError")
        ? matchSource
        : message,
    ),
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
  const detail =
    migrationCause === "dll_load_failed"
      ? classifyDllDetail(matchSource)
      : migrationCause === "missing_module"
        ? classifyModuleDetail(matchSource)
        : migrationCause === "missing_runtime"
          ? classifyRuntimeDetail(message, errno)
          : undefined;
  return {
    cause: migrationCause,
    detail,
    kind,
    errno,
    op,
    retry: kind === "transient",
    conclusion: { zh, en },
  };
}
