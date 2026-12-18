import { createWriteStream, statSync } from "node:fs";
import { lstat, mkdir, mkdtemp, rename, rm } from "node:fs/promises";
import { dirname, isAbsolute, join, posix, win32 } from "node:path";
import { pipeline } from "node:stream/promises";
import { openPromise } from "yauzl";
import type { DesktopHost } from "../shared/desktop-bridge";

export function detectJianyingDraftDir(
  platform: string,
  homeDir: string,
  env: NodeJS.ProcessEnv,
) {
  const paths = platform === "win32" ? win32 : posix;
  const base =
    platform === "win32"
      ? env.LOCALAPPDATA || paths.join(homeDir, "AppData", "Local")
      : paths.join(homeDir, "Movies");
  for (const name of ["JianyingPro", "CapCut"]) {
    const path = paths.join(
      base,
      name,
      "User Data",
      "Projects",
      "com.lveditor.draft",
    );
    if (statSync(path, { throwIfNoEntry: false })?.isDirectory())
      return { path, detected: true };
  }
  return { path: null, detected: false };
}

export function validateDraftEntry(name: string, attributes: number) {
  const type = (attributes >>> 16) & 0o170000;
  const parts = name.replace(/\/$/, "").split("/");
  if (
    (type && type !== 0o100000 && type !== 0o040000) ||
    parts.some(
      (part) =>
        !part ||
        /[\\:\0]|[. ]$/.test(part) ||
        /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(part),
    )
  )
    throw Error("Unsafe draft entry");
  return parts;
}

export async function extractDraft(archive: string, root: string) {
  // Never traverse existing draft directories, including links and junctions.
  const stage = await mkdtemp(join(root, ".arcreel-draft-"));
  try {
    const zip = await openPromise(archive, { strictFileNames: true });
    let draft: string | undefined;
    let content = false;
    try {
      for await (const entry of zip.eachEntry()) {
        const [name, ...parts] = validateDraftEntry(
          entry.fileName,
          entry.externalFileAttributes,
        );
        draft ??= name;
        if (name !== draft) throw Error("Multiple draft folders");
        if (entry.fileName.endsWith("/")) continue;
        if (!parts.length) throw Error("Missing draft folder");
        if (parts.length === 1 && /^draft_(content|info)\.json$/.test(parts[0]))
          content = true;
        const file = join(stage, ...parts);
        await mkdir(dirname(file), { recursive: true });
        await pipeline(
          await zip.openReadStreamPromise(entry),
          createWriteStream(file, { flags: "wx" }),
        );
      }
    } finally {
      zip.close();
    }
    if (!draft || !content) throw Error("Invalid draft archive");
    const installedPath = join(root, draft);
    if (
      await lstat(installedPath).catch((e) => {
        if (e.code !== "ENOENT") throw e;
      })
    )
      throw Error("Draft already exists");
    await rename(stage, installedPath);
    return { installedPath };
  } finally {
    await rm(stage, { recursive: true, force: true });
  }
}

export async function installJianyingDraft(
  {
    downloadUrl,
    draftRootDir,
    authToken,
  }: Parameters<DesktopHost["export"]["installJianyingDraft"]>[0],
  origin: string,
) {
  const url = new URL(downloadUrl, origin);
  if (
    url.origin !== origin ||
    !/^\/api\/v1\/projects\/[^/]+\/edit-timelines\/[^/]+\/jianying-draft\/download$/.test(
      url.pathname,
    ) ||
    !isAbsolute(draftRootDir)
  )
    throw Error("Invalid draft request");
  const temp = await mkdtemp(join(draftRootDir, ".arcreel-download-"));
  try {
    const res = await fetch(url, {
      redirect: "error",
      headers: authToken ? { Authorization: "Bearer " + authToken } : {},
    });
    if (!res.ok || !res.body)
      throw Error("Download failed (" + res.status + ")");
    const file = join(temp, "draft.zip");
    await pipeline(res.body, createWriteStream(file, { flags: "wx" }));
    return await extractDraft(file, draftRootDir);
  } finally {
    await rm(temp, { recursive: true, force: true });
  }
}
