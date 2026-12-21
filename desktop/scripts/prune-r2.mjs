import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const ARTIFACT_RE =
  /^ArcReel-(\d+\.\d+\.\d+)(?:-[0-9A-Za-z.+-]+)?\.(?:dmg|zip|exe)(?:\.blockmap)?$/;

export function normalizePrefix(prefix) {
  if (typeof prefix !== "string") {
    throw new Error("R2 prefix must be a non-empty string");
  }
  const trimmed = prefix.trim().replace(/^\/+/, "");
  if (!trimmed) {
    throw new Error("Refusing to prune empty R2 prefix");
  }
  return trimmed.endsWith("/") ? trimmed : `${trimmed}/`;
}

export function parseArtifactVersion(name) {
  if (typeof name !== "string" || name.includes("/")) return null;
  const match = name.match(ARTIFACT_RE);
  return match ? match[1] : null;
}

export function compareSemverDesc(a, b) {
  const pa = a.split(".").map(Number);
  const pb = b.split(".").map(Number);
  return pb[0] - pa[0] || pb[1] - pa[1] || pb[2] - pa[2];
}

/**
 * @param {string} releaseDir
 * @returns {string[]}
 */
export function extractVersionsFromReleaseDir(releaseDir) {
  const versions = new Set();
  for (const feedName of ["latest-mac.yml", "latest.yml"]) {
    const feedPath = join(releaseDir, feedName);
    if (!existsSync(feedPath)) continue;
    const raw = readFileSync(feedPath, "utf8");
    const match = raw.match(/^version:\s*['"]?(\d+\.\d+\.\d+)/m);
    if (match) versions.add(match[1]);
  }
  return [...versions];
}

/**
 * @param {string[]} keys
 * @param {{ prefix: string, keep?: number, protectVersions?: string[] }} options
 */
export function planPrune(keys, { prefix, keep = 3, protectVersions = [] }) {
  const normalizedPrefix = normalizePrefix(prefix);
  if (!Number.isInteger(keep) || keep < 1) {
    throw new Error(`Invalid keep count: ${keep}`);
  }

  const versioned = [];
  const versions = new Set();
  for (const key of keys) {
    if (typeof key !== "string" || !key.startsWith(normalizedPrefix)) continue;
    const name = key.slice(normalizedPrefix.length);
    const version = parseArtifactVersion(name);
    if (!version) continue;
    versioned.push({ key, version });
    versions.add(version);
  }

  const sortedVersions = [...versions].sort(compareSemverDesc);
  const keepSet = new Set(sortedVersions.slice(0, keep));
  for (const v of protectVersions) {
    if (typeof v === "string" && /^\d+\.\d+\.\d+$/.test(v)) {
      keepSet.add(v);
    }
  }

  const pruneVersions = sortedVersions.filter((v) => !keepSet.has(v));
  const pruneSet = new Set(pruneVersions);
  const deleteKeys = versioned
    .filter((item) => pruneSet.has(item.version))
    .map((item) => item.key);

  return {
    keepVersions: sortedVersions.filter((v) => keepSet.has(v)),
    pruneVersions,
    deleteKeys,
  };
}

function listObjects({ bucket, endpoint, prefix }) {
  const keys = [];
  let token;
  do {
    const args = [
      "s3api",
      "list-objects-v2",
      "--bucket",
      bucket,
      "--prefix",
      prefix,
      "--endpoint-url",
      endpoint,
      "--output",
      "json",
    ];
    if (token) args.push("--continuation-token", token);
    const raw = execFileSync("aws", args, { encoding: "utf8" });
    const page = JSON.parse(raw || "{}");
    for (const item of page.Contents ?? []) {
      if (item.Key) keys.push(item.Key);
    }
    token = page.IsTruncated ? page.NextContinuationToken : undefined;
  } while (token);
  return keys;
}

function deleteObject({ bucket, endpoint, key }) {
  execFileSync(
    "aws",
    [
      "s3api",
      "delete-object",
      "--bucket",
      bucket,
      "--key",
      key,
      "--endpoint-url",
      endpoint,
    ],
    { stdio: "inherit" },
  );
}

export function pruneR2({
  bucket,
  endpoint,
  prefix,
  keep = 3,
  protectVersions = [],
  dryRun = false,
}) {
  if (!bucket || !endpoint) {
    throw new Error("Both --bucket and --endpoint are required");
  }
  const normalizedPrefix = normalizePrefix(prefix);
  const keys = listObjects({ bucket, endpoint, prefix: normalizedPrefix });
  const plan = planPrune(keys, {
    prefix: normalizedPrefix,
    keep,
    protectVersions,
  });

  if (plan.deleteKeys.length === 0) {
    console.log(
      `[prune-r2] ${plan.keepVersions.length} version(s) under ${normalizedPrefix}, nothing to prune (keep=${keep})`,
    );
    return plan;
  }

  console.log(
    `[prune-r2] keep=[${plan.keepVersions.join(", ")}] prune=[${plan.pruneVersions.join(", ")}] files=${plan.deleteKeys.length}`,
  );
  if (dryRun) {
    for (const key of plan.deleteKeys) {
      console.log(`[prune-r2] dry-run delete ${key}`);
    }
    return plan;
  }

  for (const key of plan.deleteKeys) {
    console.log(`[prune-r2] deleting ${key}`);
    deleteObject({ bucket, endpoint, key });
  }
  console.log(`[prune-r2] deleted ${plan.deleteKeys.length} file(s)`);
  return plan;
}

const isMain =
  Boolean(process.argv[1]) &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (isMain) {
  const { values } = parseArgs({
    options: {
      bucket: { type: "string" },
      endpoint: { type: "string" },
      prefix: { type: "string", default: "arcreel/" },
      keep: { type: "string", default: "3" },
      "release-dir": { type: "string" },
      "protect-version": { type: "string", multiple: true },
      "dry-run": { type: "boolean", default: false },
    },
  });
  const keep = Number(values.keep);
  const protectVersions = [
    ...(values["protect-version"] ?? []),
    ...(values["release-dir"]
      ? extractVersionsFromReleaseDir(values["release-dir"])
      : []),
  ];
  pruneR2({
    bucket: values.bucket,
    endpoint: values.endpoint,
    prefix: values.prefix,
    keep,
    protectVersions,
    dryRun: values["dry-run"],
  });
}
