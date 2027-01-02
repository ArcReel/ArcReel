import type { LocalStatusSnapshot } from "../shared/desktop-bridge";

export const RETRY_COOLDOWN_MS = 2500;

export function createRetryGate(
  cooldownMs = RETRY_COOLDOWN_MS,
  now: () => number = Date.now,
) {
  let pending = false;
  let cooldownUntil = 0;
  return {
    begin(ts = now()) {
      if (pending || ts < cooldownUntil) return false;
      pending = true;
      cooldownUntil = ts + cooldownMs;
      return true;
    },
    settle() {
      pending = false;
    },
    reset() {
      pending = false;
      cooldownUntil = 0;
    },
    remainingMs(ts = now()) {
      return Math.max(0, cooldownUntil - ts);
    },
    disabled(ts = now()) {
      return pending || ts < cooldownUntil;
    },
  };
}

export function retryButtonLabel(base: string, remainingMs: number) {
  return remainingMs > 0
    ? `${base} (${Math.ceil(remainingMs / 1000)}s)`
    : base;
}

export function maintenance(state: LocalStatusSnapshot, zh: boolean) {
  const text = (cn: string, en: string) => (zh ? cn : en);
  const folder = state.failureCause === "data_dir";
  const choose = folder && state.dataDirSource !== "env";
  const reset = choose && state.dataDirSource === "config";
  const retry =
    !reset ||
    state.failureErrno === "ENOENT" ||
    state.failureErrno === "ENOSPC";
  return {
    choose,
    reset,
    retry,
    installer: [
      "missing_runtime",
      "missing_module",
      "dll_load_failed",
      "blocked_spawn",
      "early_exit",
    ].includes(state.failureCause ?? ""),
    path: folder ? state.dataDir : undefined,
    title: folder
      ? text("无法使用数据目录", "Can’t use this data folder")
      : text("ArcReel 暂时无法启动", "ArcReel couldn’t start"),
    reason: folder
      ? folderReason(state, text)
      : (state.conclusion?.[zh ? "zh" : "en"] ?? ""),
    hint: choose
      ? text(
          "切换目录后会自动重新启动，原目录中的项目不会移动。",
          "ArcReel will restart automatically. Existing projects stay in the original folder.",
        )
      : state.failureCause === "db_corrupt"
        ? text(
            "完成备份前，请勿修改或删除数据库文件。",
            "Do not modify or delete the database file until you have a backup.",
          )
        : text(
            "你的项目和本地数据均不受影响。",
            "Your projects and local data are safe.",
          ),
  };
}

function folderReason(
  { dataDir, dataDirSource, failureErrno }: LocalStatusSnapshot,
  text: (cn: string, en: string) => string,
) {
  if (dataDirSource === "env")
    return text(
      "环境变量 ARCREEL_DATA_DIR 指定的数据目录不可用。请修复该目录，或修改、移除此变量后重新打开应用。",
      "The data folder set by ARCREEL_DATA_DIR is unavailable. Fix the folder, or change or unset the variable and reopen the app.",
    );
  if (failureErrno === "ENOENT")
    return text(
      "找不到此目录或磁盘。请重新连接外接硬盘后重试，或选择其他目录。",
      "The folder or drive could not be found. Reconnect the drive and try again, or choose another folder.",
    );
  if (failureErrno === "ENOSPC")
    return text(
      "磁盘空间不足。请清理磁盘以释放空间，或选择其他磁盘上的目录。",
      "The disk is full. Free up space or choose a folder on another drive.",
    );
  if (dataDir && /^[a-z]:[\\/]$/i.test(dataDir))
    return text(
      `无法直接使用此磁盘的根目录。请选择一个子目录，例如 ${dataDir}ArcReel。`,
      `This drive’s root folder cannot be used directly. Choose a subfolder such as ${dataDir}ArcReel.`,
    );
  if (failureErrno === "ENOTDIR")
    return text(
      "此路径指向文件。请选择一个文件夹作为数据目录。",
      "This path points to a file. Choose a folder for your data.",
    );
  if (
    failureErrno === "EACCES" ||
    failureErrno === "EPERM" ||
    failureErrno === "EROFS"
  )
    return dataDirSource === "config"
      ? text(
          "ArcReel 没有写入此目录的权限。请选择其他目录，或恢复默认目录。",
          "ArcReel can’t write to this folder. Choose another folder or reset to the default.",
        )
      : text(
          "ArcReel 没有写入此目录的权限。请选择其他目录，或授予写入权限后重新启动。",
          "ArcReel can’t write to this folder. Choose another folder or grant write access and restart.",
        );
  return text(
    "无法写入此目录。请选择其他目录，或查看技术详情了解原因。",
    "ArcReel can’t write to this folder. Choose another folder or check the technical details.",
  );
}
