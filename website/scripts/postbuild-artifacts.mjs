#!/usr/bin/env node

import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, posix, resolve } from "node:path";

import {
  buildPath,
  cliRoot,
  htmlFile,
  locales,
  publishedDocs,
  readJson,
  REDIRECTS,
  redirectsFor,
  route,
  site,
  splitDocument,
} from "./doc-pages.mjs";
import { scanMarkdownLines } from "./markdown-scan.mjs";

function convertCards(text, prefix) {
  return text
    .replace(/^[ \t]*import\s+(?:[^;'"]*?\s+from\s+)?["'][^"'\n]+["'];?[ \t]*\n?/gm, "")
    .replace(/^[ \t]*<\/?div\b[^>]*>[ \t]*\n?|<\/div>/gm, "")
    .replace(
      /^[ \t]*<Link\b[^>]*\bto=["']([^"']+)["'][^>]*>\s*<h2\b[^>]*>(.*?)<\/h2>\s*<p\b[^>]*>(.*?)<\/p>\s*<\/Link>/gms,
      (_, url, title, body) => {
        const target = /^\/(?!\/|en\/)/.test(url) ? prefix + url : url;
        return `- [${title.trim()}](${target}): ${body.trim().replace(/\s+/g, " ")}`;
      },
    );
}

function rewriteLinks(line, base, prefix, mirrors) {
  return line
    .replace(/\]\(pathname:\/\/(\/[^\s)]*)\)/g, "]($1)")
    .replace(/(`+).*?\1|\]\((?!\/|[a-z]+:)([^\s?#)]+\.mdx?)(?=[?#)\s])/gi, (match, _code, path) => {
      if (!path) return match;
      const file = posix.resolve("/", posix.dirname(base), path);
      const url = mirrors?.get(file) ?? prefix + file.replace(/\.mdx?$/, ".md");
      return "](" + url;
    });
}

export function cleanMarkdownForAgent(raw, options = {}) {
  const { fields, body } = splitDocument(raw.replace(/\r\n/g, "\n"));
  const { htmlPath = "/", description = fields.description, mirrors } = options;
  const prefix = /^\/en(?:\/|$)/.test(htmlPath) || options.locale === "en" ? "/en" : "";
  const base = options.file ?? htmlPath.replace(/^\/en(?=\/|$)/, "");
  const title = options.title ?? fields.title ?? fields.id ?? "ArcReel";
  const header = [`# ${title}`, description && `> ${description}`, `Source: ${site}${htmlPath}`].filter(Boolean);
  const lines = body.split("\n");
  const prose = new Set(Array.from(scanMarkdownLines(body), ({ index }) => index));
  // 按连续正文段处理跨行 JSX，围栏及其内容直接输出。
  const output = [];
  let quote = false;
  function emit(line) {
    output.push(quote ? (line ? "> " + line : ">") : line);
  }
  for (let i = 0; i < lines.length;) {
    if (!prose.has(i)) {
      emit(lines[i++]);
      continue;
    }
    const start = i;
    while (prose.has(i)) i++;
    const chunk = convertCards(lines.slice(start, i).join("\n"), prefix);
    for (let line of chunk.split("\n")) {
      const heading = /^( {0,3}#{1,6}\s+.*?)\s*\{#([a-z0-9-]+)\}\s*$/.exec(line);
      if (heading) line = heading[1];
      const skip = !output.length && (!line.trim() || line === "# " + title);
      if (heading) emit('<a id="' + heading[2] + '"></a>');
      if (skip) continue;
      line = rewriteLinks(line, base, prefix, mirrors);
      const open = /^\s*:::(danger|warning|caution|tip|info|note)\b(.*)$/.exec(line);
      if (open) {
        quote = true;
        const label = open[2].trim().replace(/^\[(.*)\]$/, "$1");
        emit(`**${open[1].toUpperCase()}:**` + (label ? " " + label : ""));
      } else if (quote && /^\s*:::\s*$/.test(line)) {
        quote = false;
      } else emit(line);
    }
  }
  return header.join("\n\n") + "\n\n" + output.join("\n").replace(/\n*$/, "\n");
}

function orderedDocs(root, locale) {
  const pages = publishedDocs(root, locale);
  const categories = new Map();
  function order({ file, fields }) {
    const dirs = file.split("/").slice(0, -1);
    const keys = dirs.map((name, index) => {
      const dir = dirs.slice(0, index + 1).join("/");
      if (!categories.has(dir)) {
        const path = dir + "/_category_.json";
        const localized = resolve(root, locale.directory, path);
        categories.set(
          dir,
          readJson(existsSync(localized) ? localized : resolve(root, locales[0].directory, path)).position,
        );
      }
      return { position: categories.get(dir) ?? Infinity, name };
    });
    keys.push({ position: Number(fields.sidebar_position ?? Infinity), name: posix.basename(file) });
    return keys;
  }
  const keys = new Map(pages.map((page) => [page, order(page)]));
  return pages.sort((a, b) => {
    for (const [i, left] of keys.get(a).entries()) {
      const right = keys.get(b)[i];
      const diff = left.position - right.position || left.name.localeCompare(right.name);
      if (diff) return diff;
    }
    return 0;
  });
}

function write(path, content) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content, "utf8");
}

function injectAlternate(path, mdUrl) {
  if (!existsSync(path)) return;
  const html = readFileSync(path, "utf8");
  const head = html.split(/<\/head>/i, 1)[0];
  const tag = `<link rel="alternate" type="text/markdown" href="${mdUrl}">`;
  if (head.includes(tag)) return;
  write(path, html.replace(/<\/head>/i, `${tag}</head>`));
}

function redirectHtml({ to, hashOverrides }) {
  const overrides = JSON.stringify(hashOverrides).replaceAll("<", "\\u003c");
  return `<!doctype html>
<html><head><meta charset="utf-8">
<link rel="canonical" href="${site}${to}">
<script>
const overrides = ${overrides};
const hash = window.location.hash;
const target = ${JSON.stringify(to)};
window.location.replace(Object.hasOwn(overrides, hash.slice(1)) ? overrides[hash.slice(1)] : hash ? target.split("#")[0] + hash : target);
</script>
<meta http-equiv="refresh" content="0; url=${to}">
</head><body><a href="${to}">${to}</a></body></html>
`;
}

export function postbuildArtifacts(root, redirects = REDIRECTS) {
  for (const locale of locales) {
    const pages = orderedDocs(root, locale);
    const mirrors = new Map(pages.map((page) => ["/" + page.file, page.mdUrl]));
    const index = [locale.prefix ? "# ArcReel Documentation" : "# ArcReel 文档中心", ""];
    const full = [];
    for (const page of pages) {
      const { title, mdUrl, htmlPath, raw, fields } = page;
      const markdown = cleanMarkdownForAgent(raw, { ...page, mirrors });
      write(buildPath(root, mdUrl), markdown);
      injectAlternate(htmlFile(root, htmlPath), mdUrl);
      index.push(`- [${title}](${site}${mdUrl})` + (fields.description ? ": " + fields.description : ""));
      full.push(markdown);
    }
    write(buildPath(root, locale.prefix + "/llms.txt"), index.join("\n") + "\n");
    write(buildPath(root, locale.prefix + "/llms-full.txt"), full.join("\n---\n\n"));
    for (const redirect of redirectsFor(redirects, locale)) {
      if (pages.some((page) => route(page.htmlPath) === redirect.from))
        throw new Error("redirects 路径冲突：" + redirect.from);
      write(htmlFile(root, redirect.from), redirectHtml(redirect));
    }
  }
}

if (import.meta.main) postbuildArtifacts(cliRoot());
