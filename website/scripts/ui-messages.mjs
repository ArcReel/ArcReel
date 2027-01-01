#!/usr/bin/env node

import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { relative, resolve } from "node:path";

import { cliRoot } from "./doc-pages.mjs";
import { toPosix } from "./markdown-scan.mjs";

const UI_ROOT = "website/i18n/en";
const FOOTER_PATH = `${UI_ROOT}/docusaurus-theme-classic/footer.json`;
const CJK = /\p{Script=Han}/u;

function jsonFiles(directory) {
  if (!existsSync(directory)) return [];
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = resolve(directory, entry.name);
    if (entry.isDirectory()) return jsonFiles(path);
    return entry.isFile() && entry.name.endsWith(".json") ? [path] : [];
  });
}

function dropFooterCopyright(root) {
  const path = resolve(root, FOOTER_PATH);
  if (!existsSync(path)) return false;
  const messages = JSON.parse(readFileSync(path, "utf8"));
  if (!("copyright" in messages)) return false;
  delete messages.copyright;
  writeFileSync(path, `${JSON.stringify(messages, null, 2)}\n`, "utf8");
  return true;
}

export function untranslatedMessages(root) {
  return jsonFiles(resolve(root, UI_ROOT))
    .sort()
    .flatMap((path) =>
      Object.entries(JSON.parse(readFileSync(path, "utf8")))
        .filter(([, entry]) => CJK.test(entry?.message ?? ""))
        .map(([key, entry]) => `${toPosix(relative(root, path))}\t${key}\t${entry.message}`),
    );
}

if (import.meta.main) {
  const root = cliRoot();

  if (dropFooterCopyright(root)) console.log(`Removed the generated copyright key from ${FOOTER_PATH}.`);
  const untranslated = untranslatedMessages(root);
  if (untranslated.length === 0) {
    console.log("UI messages are translated.");
  } else {
    for (const line of untranslated) console.log(line);
    process.exitCode = 1;
  }
}
