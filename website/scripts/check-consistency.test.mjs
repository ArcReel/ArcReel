import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

test("--docs-only checks translations, anchors and UI messages without generating UI JSON", (t) => {
  const root = mkdtempSync(join(tmpdir(), "arcreel-consistency-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const website = join(root, "website");
  const scripts = join(website, "scripts");
  const docs = join(website, "docs");
  const en = join(website, "i18n/en");
  const translations = join(en, "docusaurus-plugin-content-docs/current");
  cpSync(import.meta.dirname, scripts, { recursive: true });
  mkdirSync(docs);
  mkdirSync(translations, { recursive: true });
  writeFileSync(join(docs, "index.mdx"), "<h2>首页</h2>\n");
  writeFileSync(join(translations, "index.mdx"), "<h2>Home</h2>\n");
  writeFileSync(join(en, "code.json"), '{"home":{"message":"Home"}}');
  execFileSync(process.execPath, [join(scripts, "translation-lock.mjs"), "record"]);

  // 禁止写文件和启动子进程，连先生成再还原 UI JSON 的情况也能捕获。
  const args = ["--permission", "--allow-fs-read=*", join(scripts, "check-consistency.mjs"), "--docs-only"];
  const clean = spawnSync(process.execPath, args, { encoding: "utf8" });
  assert.equal(clean.status, 0, clean.stderr);

  writeFileSync(join(docs, "index.mdx"), "<h2>新首页</h2>\n");
  writeFileSync(join(docs, "guide.md"), "# 入门\n## 甲 {#same}\n## 乙 {#same}\n");
  writeFileSync(join(en, "code.json"), '{"home":{"message":"首页"}}');
  const dirty = spawnSync(process.execPath, args, { encoding: "utf8" });
  assert.equal(dirty.status, 1);
  assert.match(dirty.stderr, /缺少译文：website\/docs\/guide.md/);
  assert.match(
    dirty.stderr,
    /源文变更后尚未确认译文：website\/docs\/index\.mdx.*（核对译文后执行：node website\/scripts\/translation-lock\.mjs record website\/docs\/index\.mdx）/,
  );
  assert.doesNotMatch(dirty.stderr, /缺少译文：.*translation-lock/);
  assert.match(dirty.stderr, /guide.md:1 标题缺少显式锚点/);
  assert.match(dirty.stderr, /guide.md 锚点 id「same」在同页内重复/);
  assert.match(dirty.stderr, /英文站点界面消息含中文：.*code.json/);
});
