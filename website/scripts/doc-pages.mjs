import { existsSync, readFileSync } from "node:fs";
import { posix, resolve } from "node:path";

import { walkMarkdownFiles } from "./markdown-scan.mjs";

export const site = "https://docs.arc-reel.com";
export const locales = [
  { prefix: "", directory: "website/docs" },
  { prefix: "/en", directory: "website/i18n/en/docusaurus-plugin-content-docs/current" },
];

export const REDIRECTS = [
  {
    from: "/guide/upgrade-1.0",
    to: "/ops/upgrade-from-0.x",
    hashOverrides: {
      "migrate-to-desktop": "/ops/deployment#migrate-to-desktop",
    },
  },
];

export function cliRoot() {
  const index = process.argv.indexOf("--root");
  return index === -1 ? resolve(import.meta.dirname, "../..") : resolve(process.argv[index + 1]);
}

export function readJson(path) {
  return existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : {};
}

// 只读取文档约定的顶层标量，不解析嵌套 YAML。
const frontmatter = /^\uFEFF?---[ \t]*\r?\n([\s\S]*?)^---[ \t]*(?:\r?\n|$)/m;
export function splitDocument(raw) {
  const match = frontmatter.exec(raw);
  if (!match || match.index !== 0) return { fields: {}, body: raw };
  const fields = {};
  const lines = match[1].split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const entry = /^(["']?)([\w-]+)\1\s*:\s*(.*)$/.exec(lines[i]);
    if (!entry) continue;
    let value = entry[3].trim();
    if (/^[>|][-+]?$/.test(value)) {
      const parts = [];
      while (/^\s/.test(lines[i + 1] ?? "")) parts.push(lines[++i].trim());
      value = parts.join(" ");
    } else if (value.startsWith("'")) {
      value = value.match(/^'((?:''|[^'])*)'/)?.[1].replaceAll("''", "'") ?? "";
    } else if (value.startsWith('"')) {
      value = JSON.parse(value.match(/^"(?:\\.|[^"\\])*"/)?.[0] ?? '""');
    } else {
      value = value.replace(/(?:^|\s+)#.*$/, "");
      if (/^(?:null|~)$/i.test(value)) value = "";
    }
    fields[entry[2]] = value;
  }
  return { fields, body: raw.slice(match[0].length) };
}

export function parseFrontmatter(raw) {
  return splitDocument(raw).fields;
}

export function validDescription(value) {
  return Boolean(value?.trim()) && !value.includes("{#") && !value.trim().endsWith("}");
}

export function documents(root, { directory }) {
  const base = resolve(root, directory);
  return walkMarkdownFiles(base, ".").map((file) => {
    const raw = readFileSync(resolve(base, file), "utf8");
    return { file, raw, fields: parseFrontmatter(raw) };
  });
}

export function route(path) {
  return path.replace(/\/+$/, "") || "/";
}

export function publishedDocs(root, locale) {
  return documents(root, locale)
    .filter(({ file, fields }) => fields.draft !== "true" && !/(^|\/)_/.test(file))
    .map((doc) => {
      const { file, fields } = doc;
      const name = posix.basename(file, posix.extname(file));
      const path = fields.slug ?? (name === "index" ? "" : name);
      const local = route(posix.resolve("/", posix.dirname(file), path));
      const htmlPath = locale.prefix + local;
      const mdUrl = locale.prefix + (local === "/" ? "/index" : local) + ".md";
      return { ...doc, htmlPath, mdUrl, title: fields.title || fields.id || name };
    });
}

export function redirectsFor(redirects, { prefix }) {
  function localized(path) {
    if (!/^\/(?!\/)[\w./-]*(?:#[\w-]+)?$/.test(path) || path.split("/").some((part) => part === ".." || part === ".")) {
      throw new Error(`重定向路径无效：${path}`);
    }
    return prefix + path;
  }
  return redirects.map(({ from, to, hashOverrides = {} }) => ({
    from: route(localized(from)),
    to: localized(to),
    hashOverrides: Object.fromEntries(Object.entries(hashOverrides).map(([hash, path]) => [hash, localized(path)])),
  }));
}

export function buildPath(root, url) {
  return resolve(root, "website/build", "." + url);
}

export function htmlFile(root, url) {
  return buildPath(root, route(url) === "/" ? "/index.html" : route(url) + "/index.html");
}
