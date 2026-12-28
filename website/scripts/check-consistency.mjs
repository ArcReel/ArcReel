#!/usr/bin/env node

import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, posix, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { documents, locales, publishedDocs, REDIRECTS, redirectsFor, route, validDescription } from "./doc-pages.mjs";
import { scanMarkdownLines, walkMarkdownFiles } from "./markdown-scan.mjs";
import { translationStatus } from "./translation-lock.mjs";
import { untranslatedMessages } from "./ui-messages.mjs";

const websiteDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(websiteDir, "..");

function toPosix(path) {
  return path.split(sep).join("/");
}

function checkDocTranslations() {
  const labels = {
    missing: "缺少译文",
    stale: "源文变更后尚未确认译文",
    orphan: "译文或锁条目缺少有效源文件",
    frontmatter: "译文的非翻译元数据与源文不一致",
    anchors: "译文的章节锚点与源文不一致",
  };
  const cwd = resolve(process.cwd());
  const inRepo = cwd === repoRoot || cwd.startsWith(`${repoRoot}${sep}`);
  const lockDir = inRepo ? toPosix(relative(cwd, resolve(websiteDir, "scripts"))) : "website/scripts";
  const lockPrefix = lockDir ? `${lockDir}/` : "";
  return translationStatus(repoRoot).map(({ source, target, state }) => {
    const hint = state === "stale" ? `（核对译文后执行：node ${lockPrefix}translation-lock.mjs record ${source}）` : "";
    return `${labels[state]}：${[source, target].filter(Boolean).join(" ⇄ ")}${hint}`;
  });
}

// index.mdx 的首页卡片标题是 JSX `<h2>`，`{#id}` 语法在 JSX 里不生效，无法补锚点。这里显式登记
// 豁免文件，而不是让扫描器对 JSX 标题沉默：新增 .mdx 若引入未登记的 JSX 标题会在此处 fail，逼
// 审查者显式决定豁免还是改回 Markdown 标题；已登记文件若不再含 JSX 标题也会 fail（登记项过期，
// 须及时摘除）。登记路径相对文档根，源与各 locale 译文里的同名副本一并豁免。
const JSX_HEADING_EXEMPT_DOCS = new Set(["index.mdx"]);

const TRANSLATION_DOCS_SUFFIX = "docusaurus-plugin-content-docs/current";

function docRoots() {
  const i18nDir = resolve(websiteDir, "i18n");
  if (!existsSync(i18nDir)) return ["docs"];
  const localeRoots = readdirSync(i18nDir, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => `i18n/${entry.name}/${TRANSLATION_DOCS_SUFFIX}`)
    .filter((root) => existsSync(resolve(websiteDir, root)))
    .sort();
  return ["docs", ...localeRoots];
}

function checkAnchors() {
  const problems = [];
  const exemptDocsFound = new Set();

  for (const root of docRoots()) {
    const jsxHeadingDocs = new Set();
    const docPaths = new Set();

    for (const file of walkMarkdownFiles(websiteDir, root)) {
      const docPath = toPosix(relative(root, file));
      docPaths.add(docPath);
      const seenAnchors = new Set();

      for (const { index, line, hashes, anchor, hasJsxHeading } of scanMarkdownLines(
        readFileSync(resolve(websiteDir, file), "utf8"),
      )) {
        if (hasJsxHeading) jsxHeadingDocs.add(docPath);
        if (hashes === null) continue;

        if (anchor === null) {
          problems.push(`${file}:${index + 1} 标题缺少显式锚点 {#id}：${line.trim()}`);
          continue;
        }
        if (seenAnchors.has(anchor)) {
          problems.push(`${file} 锚点 id「${anchor}」在同页内重复`);
        }
        seenAnchors.add(anchor);
      }
    }

    for (const docPath of jsxHeadingDocs) {
      if (!JSX_HEADING_EXEMPT_DOCS.has(docPath)) {
        problems.push(
          `${root}/${docPath} 含 JSX 标题标签但 ${docPath} 未登记在 check-consistency.mjs 的 ` +
            "JSX_HEADING_EXEMPT_DOCS 中——要么改回带 {#id} 的 Markdown 标题，要么显式登记豁免",
        );
      }
    }
    for (const docPath of JSX_HEADING_EXEMPT_DOCS) {
      if (!docPaths.has(docPath)) continue;
      exemptDocsFound.add(docPath);
      if (!jsxHeadingDocs.has(docPath)) {
        problems.push(
          `${root}/${docPath} 已不含 JSX 标题标签，若各 locale 副本均已如此，请从 JSX_HEADING_EXEMPT_DOCS 摘除 ${docPath}`,
        );
      }
    }
  }

  for (const docPath of JSX_HEADING_EXEMPT_DOCS) {
    if (!exemptDocsFound.has(docPath)) {
      problems.push(`${docPath} 登记在 JSX_HEADING_EXEMPT_DOCS 中但源与各 locale 译文均无此文件，登记项已过期，请摘除`);
    }
  }

  return problems;
}

function checkDescriptions() {
  return locales.flatMap((locale) =>
    documents(repoRoot, locale)
      .filter(({ fields }) => !validDescription(fields.description))
      .map(({ file }) => `${locale.directory}/${file} 缺少有效的 description，摘要不能为空或含锚点残片`),
  );
}

function filesUnder(dir, pattern) {
  const base = resolve(repoRoot, dir);
  if (!existsSync(base)) return [];
  return readdirSync(base, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && pattern.test(entry.name))
    .map((entry) => toPosix(relative(repoRoot, resolve(entry.parentPath, entry.name))))
    .sort();
}

function* repoInboundLinks() {
  function* both(path, consumer) {
    for (const { prefix } of locales) yield { url: prefix + "/" + path.replace(/^\/+/, ""), consumer };
  }
  for (const file of filesUnder("frontend/src", /\.[jt]sx?$/)) {
    if (/\.(?:test|spec)\./.test(file)) continue;
    const source = readFileSync(resolve(repoRoot, file), "utf8");
    for (const [, , path] of source.matchAll(/\bgetDocsPageUrl\s*\([^,]+,\s*(["'`])([^"'`]+)\1/g)) {
      yield* both(path, file);
    }
  }
  for (const file of ["README.md", "README.en.md", "docs/dockerhub-README.md"]) {
    if (!existsSync(resolve(repoRoot, file))) continue;
    const source = readFileSync(resolve(repoRoot, file), "utf8");
    for (const [, url] of source.matchAll(/https:\/\/docs\.arc-reel\.com(\/[\w./%#?=&~-]*)/g)) {
      yield { url: url.replace(/[.]$/, ""), consumer: file };
    }
  }
  const routes = new Map(publishedDocs(repoRoot, locales[0]).map((doc) => [doc.file, doc.htmlPath]));
  for (const file of filesUnder("docs/agents", /\.md$/)) {
    const source = readFileSync(resolve(repoRoot, file), "utf8");
    for (const [, link, anchor = ""] of source.matchAll(/\]\(<?((?:\.\.?\/)*website\/docs\/[^\s)#>]*)(#[^\s)>]+)?/g)) {
      const path = posix.join(posix.dirname(file), link);
      const key = path.replace(/^website\/docs\//, "");
      const url = key === "" ? "/" : (routes.get(key) ?? "/" + key.replace(/\.mdx?$/, ""));
      yield { url: url + anchor, consumer: file };
    }
  }
}

function checkRepoDocLinks() {
  const anchorsByRoute = new Map();
  for (const locale of locales) {
    for (const { htmlPath, raw } of publishedDocs(repoRoot, locale)) {
      anchorsByRoute.set(
        route(htmlPath),
        new Set(Array.from(scanMarkdownLines(raw), (line) => line.anchor).filter(Boolean)),
      );
    }
  }
  const redirects = new Map();
  const problems = new Set();
  const verify = (url, consumer) => {
    const [path, hash] = url.split("#");
    const anchors = anchorsByRoute.get(route(path.split("?")[0]));
    if (!anchors || (hash && !anchors.has(hash))) problems.add(`${consumer} 引用的文档或锚点不存在：${url}`);
  };
  for (const locale of locales) {
    for (const redirect of redirectsFor(REDIRECTS, locale)) {
      redirects.set(redirect.from, redirect);
      if (anchorsByRoute.size > 0 && anchorsByRoute.has(redirect.from)) {
        problems.add(`redirects 路径冲突：${redirect.from}`);
      }
    }
  }
  for (const { url, consumer } of repoInboundLinks()) {
    const [path, hash] = url.split("#");
    const redirect = redirects.get(route(path.split("?")[0]));
    if (!redirect) {
      verify(url, consumer);
    } else {
      const { to, hashOverrides } = redirect;
      const target = !hash
        ? to
        : Object.hasOwn(hashOverrides, hash)
          ? hashOverrides[hash]
          : to.split("#")[0] + "#" + hash;
      verify(target, `${consumer}（${url}）`);
    }
  }
  return [...problems];
}

// footer.json 的 `copyright` 键会把 write-translations 运行那一刻的年份写死进英文译文，
// 而站点配置按当前年份动态求值版权文案——两者逐年错开。故意不提交该键，让其在渲染期
// 回退到源语言的动态求值，不计入完整性校验。
const UI_JSON_FILES = [
  "i18n/en/code.json",
  "i18n/en/docusaurus-theme-classic/navbar.json",
  "i18n/en/docusaurus-theme-classic/footer.json",
  "i18n/en/docusaurus-plugin-content-docs/current.json",
];
const KNOWN_OMITTED_KEYS = new Map([["i18n/en/docusaurus-theme-classic/footer.json", new Set(["copyright"])]]);

function readKeys(relativePath) {
  const path = resolve(websiteDir, relativePath);
  if (!existsSync(path)) return new Set();
  return new Set(Object.keys(JSON.parse(readFileSync(path, "utf8"))));
}

function checkUiJsonKeys() {
  const problems = [];
  const before = new Map(UI_JSON_FILES.map((file) => [file, readKeys(file)]));
  // write-translations 会就地改写委托文件。恢复用内存快照按字节写回，而不是 git checkout：
  // 后者会连同工作区里尚未提交的译文编辑一起抹掉（本地跑这个检查的正是刚编辑完 UI JSON 的人），
  // 且原本不存在、被 write-translations 新建的文件也无法靠 checkout 清除。
  const snapshots = new Map(
    UI_JSON_FILES.map((file) => {
      const path = resolve(websiteDir, file);
      return [file, existsSync(path) ? readFileSync(path) : null];
    }),
  );

  try {
    execFileSync("pnpm", ["exec", "docusaurus", "write-translations", "--locale", "en"], {
      cwd: websiteDir,
      stdio: "pipe",
    });
    for (const file of UI_JSON_FILES) {
      const beforeKeys = before.get(file);
      const omitted = KNOWN_OMITTED_KEYS.get(file) ?? new Set();
      const missing = [...readKeys(file)].filter((key) => !beforeKeys.has(key) && !omitted.has(key));
      if (missing.length > 0) {
        problems.push(`${file} 缺少 write-translations 生成的 key：${missing.join(", ")}`);
      }
    }
  } finally {
    for (const [file, content] of snapshots) {
      const path = resolve(websiteDir, file);
      if (content === null) rmSync(path, { force: true });
      else writeFileSync(path, content);
    }
  }

  return problems;
}

const docsOnly = process.argv.includes("--docs-only");
const problems = [
  ...checkDocTranslations(),
  ...checkAnchors(),
  ...checkDescriptions(),
  ...checkRepoDocLinks(),
  ...(docsOnly ? [] : checkUiJsonKeys()),
  ...untranslatedMessages(repoRoot).map((entry) => `英文站点界面消息含中文：${entry}`),
];

if (problems.length > 0) {
  console.error("一致性检查未通过：");
  for (const problem of problems) console.error(`  - ${problem}`);
  process.exitCode = 1;
} else if (docsOnly) {
  console.log("文档一致性检查通过：译文已同步，标题锚点、摘要与仓库入链完整，英文站点界面消息不含中文。");
} else {
  console.log("一致性检查通过：文档译文已同步，标题锚点、摘要与仓库入链完整，英文站点界面文案齐全。");
}
