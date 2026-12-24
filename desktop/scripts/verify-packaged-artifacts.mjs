import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createReadStream, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { parse } from "yaml";
import pkg from "../package.json" with { type: "json" };

export const distDir = resolve(import.meta.dirname, "../dist");
export const dmg = `ArcReel-${pkg.version}-arm64.dmg`;
export const installer = `ArcReel-${pkg.version}-x64-setup.exe`;
const zip = `ArcReel-${pkg.version}-arm64-mac.zip`;

export async function verify(dist, platform = process.platform) {
  const mac = platform === "darwin";
  assert(mac || platform === "win32", "Unsupported desktop platform");
  const resources = join(
    dist,
    mac ? "mac-arm64/ArcReel.app/Contents/Resources" : "win-unpacked/resources",
  );
  const manifest = JSON.parse(
    readFileSync(join(resources, "runtime/runtime-manifest.json"), "utf8"),
  );
  assert.equal(
    manifest.target,
    mac ? "darwin-arm64" : "win32-x64",
    "Wrong runtime target",
  );
  assert(
    Number.isSafeInteger(manifest.file_count) &&
      manifest.file_count > 0 &&
      manifest.file_count <= 16000,
    "Invalid runtime file_count",
  );
  assert.equal(manifest.frontend, true, "Runtime missing frontend");

  const feed = parse(readFileSync(join(resources, "app-update.yml"), "utf8"));
  assert.equal(feed.provider, "generic");
  assert.equal(
    feed.url,
    process.env.ARCREEL_UPDATE_URL || "https://download.arc-reel.com/arcreel/",
  );
  const raw = readFileSync(
    join(dist, mac ? "latest-mac.yml" : "latest.yml"),
    "utf8",
  );
  if (mac) {
    assert(statSync(join(dist, dmg)).size > 0, "Empty DMG");
  } else {
    assert(
      statSync(join(dist, installer + ".blockmap")).size > 0,
      "Empty Windows blockmap",
    );
    assert.doesNotMatch(raw, /publisherName/i);
    assert(
      !Object.hasOwn(feed, "publisherName"),
      "Unexpected publisherName in app-update.yml",
    );
    const exe = readFileSync(join(dist, "win-unpacked/ArcReel.exe"));
    const start = exe.indexOf("<assembly ");
    const end = exe.indexOf("</assembly>", start);
    assert(start >= 0 && end > start, "Missing Windows manifest");
    assert.match(
      exe.toString("utf8", start, end),
      /<longPathAware\b[^>]*>\s*true\s*<\/longPathAware>/,
    );
  }

  const latest = parse(raw);
  assert.equal(latest.version, pkg.version);
  const artifact = mac ? zip : installer;
  const entry = latest.files?.find((file) => file.url === artifact);
  assert(entry, `Update metadata must include ${artifact}`);
  const hash = createHash("sha512");
  for await (const chunk of createReadStream(join(dist, artifact)))
    hash.update(chunk);
  assert.equal(entry.sha512, hash.digest("base64"), "Incorrect update sha512");
  if (latest.path) {
    assert.equal(latest.path, artifact);
    assert.equal(latest.sha512, entry.sha512);
  }
  console.log(
    `PASS ${artifact} sha512, ${manifest.target}, ${manifest.file_count} runtime files, ${feed.url}`,
  );
}

if (import.meta.main) {
  const { values } = parseArgs({ options: { dist: { type: "string" } } });
  await verify(resolve(values.dist ?? distDir));
}
