import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import test from "node:test";
import { runInNewContext } from "node:vm";

import { tempRepo } from "./temp-repo.mjs";
import { cleanMarkdownForAgent, postbuildArtifacts } from "./postbuild-artifacts.mjs";

function makeTempRepo(t) {
  const root = tempRepo(t);
  const write = (rel, content) => {
    const target = join(root, rel);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, content, "utf8");
  };
  const page = (file, title, pos, body = "") => {
    const slug = file === "index.mdx" ? "\nslug: /" : "";
    const content = `---\ntitle: ${title}\ndescription: ${title} summary\nsidebar_position: ${pos}${slug}\n---\n\n# ${title} {#top}\n\n${body}\n`;
    write(`website/docs/${file}`, content);
    write(`website/i18n/en/docusaurus-plugin-content-docs/current/${file}`, content);
    const routePath = file === "index.mdx" ? "" : file.replace(/\.mdx?$/, "");
    for (const prefix of ["", "en/"]) {
      const out = routePath ? `${prefix}${routePath}/index.html` : `${prefix}index.html`;
      write(`website/build/${out}`, `<!doctype html><html><head></head><body><h1>${title}</h1></body></html>`);
    }
  };
  const read = (rel) => readFileSync(join(root, "website/build", rel), "utf8");
  return { root, write, page, read };
}

test("cleans MDX cards, headings and pathname links while preserving fenced examples verbatim", () => {
  const table = "| A | B |\n| - | - |\n| 1 | 2 |\n\n- `[example](./a.md)`";
  const code =
    "````md title=test\n## Code {#code}\n```\n:::warning\nimport Link from 'x';\n[x](./x.md)\n<div className='sample'>\n````";
  const raw = `---
title: Home
description: "Read me"
---
import Link from "@docusaurus/Link";

# Home {#home}

<div className="row">
  <div className="col">
    <Link className="card" to="/guide/start">
      <h2 className="title">Start</h2>
      <p>My task.</p>
    </Link>
  </div>
</div>

## Tasks {#tasks}

${table}

[llms.txt](pathname:///en/llms.txt)

${code}
`;
  const result = cleanMarkdownForAgent(raw, { htmlPath: "/en/" });
  assert.ok(result.startsWith("# Home\n\n> Read me\n\nSource: https://docs.arc-reel.com/en/\n"));
  assert.ok(result.includes("- [Start](/en/guide/start): My task."));
  assert.ok(result.includes("[llms.txt](/en/llms.txt)"));
  assert.ok(result.includes('<a id="home"></a>'));
  assert.ok(result.includes('<a id="tasks"></a>\n## Tasks'));
  assert.ok(result.includes(table));
  assert.ok(result.includes(code));
  assert.doesNotMatch(result.replace(code, ""), /className|import Link|\{#|<div|<\/div>|pathname:\/\//);
  assert.equal(result.match(/# Home/g).length, 1);
});

test("localizes relative links, retains external URLs and converts titled admonitions", () => {
  const raw = `[model](./providers.md#billing) [ops](../ops/deployment.mdx) [external](https://example.com/x.md)
:::danger[Data loss]
Back up.
:::
:::warning Stop
Wait.
:::`;
  const result = cleanMarkdownForAgent(raw, { htmlPath: "/en/guide/start", title: "Start" });
  assert.ok(
    result.includes(
      "[model](/en/guide/providers.md#billing) [ops](/en/ops/deployment.md) [external](https://example.com/x.md)",
    ),
  );
  assert.ok(result.includes("> **DANGER:** Data loss\n> Back up.\n> **WARNING:** Stop\n> Wait."));
  for (const kind of ["note", "info", "caution", "tip"]) {
    assert.ok(
      cleanMarkdownForAgent(":::" + kind + "\nBody\n:::").includes("> **" + kind.toUpperCase() + ":**\n> Body"),
    );
  }
});

test("orders both indexes by category and position, supports --root and avoids duplicate alternates", (t) => {
  const { root, page, write, read } = makeTempRepo(t);
  page("index.mdx", "Home", 0);
  page("ops/last.md", "Last", 2);
  page("ops/first.md", "First", 1);
  page("guide/start.md", "Start", 1, "[Home](../index.mdx)");
  write("website/docs/guide/draft.md", "---\ndraft: true\n---");
  write("website/docs/guide/_category_.json", '{"position":2}');
  write("website/docs/ops/_category_.json", '{"position":1}');
  execFileSync(process.execPath, [join(import.meta.dirname, "postbuild-artifacts.mjs"), "--root", root]);
  for (const prefix of ["", "en/"]) {
    const index = read(prefix + "llms.txt");
    assert.match(index, /\[Home\].*\n- \[First\].*\n- \[Last\].*\n- \[Start\]/);
    assert.doesNotMatch(index, /draft/);
    const full = read(prefix + "llms-full.txt");
    assert.deepEqual(full.match(/^# .*$/gm), ["# Home", "# First", "# Last", "# Start"]);
    assert.ok(full.includes("[Home](/" + prefix + "index.md)"));
    assert.ok(read(prefix + "index.md").includes("Source: https://docs.arc-reel.com/" + prefix));
    const html = read(prefix + "guide/start/index.html");
    assert.equal(html.match(/text\/markdown/g).length, 1);
    assert.ok(html.includes('href="/' + prefix + 'guide/start.md"></head>'));
  }
  postbuildArtifacts(root, []);
  for (const prefix of ["", "en/"]) {
    assert.equal(read(prefix + "guide/start/index.html").match(/text\/markdown/g).length, 1);
  }
});

test("redirect scripts preserve unknown fragments and use localized overrides", (t) => {
  const { root, read } = makeTempRepo(t);
  postbuildArtifacts(root, [{ from: "/guide/old", to: "/ops/new", hashOverrides: { install: "/guide/start#setup" } }]);
  for (const prefix of ["", "en/"]) {
    const html = read(prefix + "guide/old/index.html");
    assert.ok(html.includes('content="0; url=/' + prefix + 'ops/new"'));
    assert.ok(html.includes('rel="canonical" href="https://docs.arc-reel.com/' + prefix + 'ops/new"'));
    assert.ok(html.includes('<a href="/' + prefix + 'ops/new">'));
    const script = html.match(/<script>([\s\S]+)<\/script>/)[1];
    for (const [hash, path] of [
      ["", "ops/new"],
      ["#other", "ops/new#other"],
      ["#install", "guide/start#setup"],
    ]) {
      let target;
      runInNewContext(script, {
        window: {
          location: {
            hash,
            replace: (url) => {
              target = url;
            },
          },
        },
      });
      assert.equal(target, "/" + prefix + path);
    }
  }
});
