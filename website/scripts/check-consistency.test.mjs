import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

test("--docs-only checks translations, anchors, descriptions, inbound links and UI messages without generating UI JSON", (t) => {
  const root = mkdtempSync(join(tmpdir(), "arcreel-consistency-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const website = join(root, "website");
  const scripts = join(website, "scripts");
  const docs = join(website, "docs");
  const en = join(website, "i18n/en");
  const translations = join(en, "docusaurus-plugin-content-docs/current");
  cpSync(import.meta.dirname, scripts, { recursive: true });
  mkdirSync(join(docs, "guide"), { recursive: true });
  mkdirSync(join(translations, "guide"), { recursive: true });
  mkdirSync(join(root, "frontend/src"), { recursive: true });
  writeFileSync(join(docs, "index.mdx"), "---\nslug: /\ndescription: 首页摘要\n---\n<h2>首页</h2>\n");
  writeFileSync(join(translations, "index.mdx"), "---\nslug: /\ndescription: Home summary\n---\n<h2>Home</h2>\n");
  writeFileSync(
    join(docs, "guide/faq.md"),
    "---\ndescription: 常见问题\n---\n# 常见问题 {#faq}\n## 登录 {#login}\n示例 `<h2>示例</h2>`\n",
  );
  writeFileSync(
    join(translations, "guide/faq.md"),
    "---\ndescription: FAQ\n---\n# FAQ {#faq}\n## Login {#login}\n`` `<h2>Sample</h2>` ``\n",
  );
  writeFileSync(join(root, "frontend/src/Help.tsx"), 'export const url = getDocsPageUrl("zh", "guide/faq#login");\n');
  writeFileSync(join(root, "README.md"), "[FAQ](https://docs.arc-reel.com/guide/faq#login)\n");
  writeFileSync(join(root, "README.en.md"), "[FAQ](https://docs.arc-reel.com/en/guide/faq#login)\n");
  writeFileSync(join(en, "code.json"), '{"home":{"message":"Home"}}');
  execFileSync(process.execPath, [join(scripts, "translation-lock.mjs"), "record"]);

  // 禁止写文件和启动子进程，连先生成再还原 UI JSON 的情况也能捕获。
  const args = ["--permission", "--allow-fs-read=*", join(scripts, "check-consistency.mjs"), "--docs-only"];
  const clean = spawnSync(process.execPath, args, { encoding: "utf8" });
  assert.equal(clean.status, 0, clean.stderr);

  writeFileSync(join(docs, "index.mdx"), "---\nslug: /\ndescription: 首页}\n---\n<h2>新首页</h2>\n");
  writeFileSync(join(docs, "guide.md"), "# 入门\n## 甲 {#same}\n## 乙 {#same}\n`<code>` <h2>未登记</h2>\n");
  writeFileSync(join(root, "README.md"), "[Broken](https://docs.arc-reel.com/guide/faq#missing)\n");
  writeFileSync(join(en, "code.json"), '{"home":{"message":"首页"}}');
  const dirty = spawnSync(process.execPath, args, { encoding: "utf8" });
  assert.equal(dirty.status, 1);
  assert.match(dirty.stderr, /缺少译文：website\/docs\/guide.md/);
  assert.match(
    dirty.stderr,
    /源文变更后尚未确认译文：website\/docs\/index\.mdx.*（核对译文后执行：node website\/scripts\/translation-lock\.mjs record website\/docs\/index\.mdx）/,
  );
  assert.doesNotMatch(dirty.stderr, /缺少译文：.*translation-lock/);
  assert.match(dirty.stderr, /guide.md 含 JSX 标题标签/);
  assert.match(dirty.stderr, /guide.md:1 标题缺少显式锚点/);
  assert.match(dirty.stderr, /guide.md 锚点 id「same」在同页内重复/);
  assert.match(dirty.stderr, /website\/docs\/index\.mdx 缺少有效的 description/);
  assert.match(dirty.stderr, /README\.md 引用的文档或锚点不存在：\/guide\/faq#missing/);
  assert.match(dirty.stderr, /英文站点界面消息含中文：.*code.json/);
});
