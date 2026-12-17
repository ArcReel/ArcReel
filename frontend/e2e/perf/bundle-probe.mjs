#!/usr/bin/env node
// Measure gzip bytes per emitted asset with Node zlib. Caps use decimal kB.
import { readdirSync, readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const directory = new URL("../../dist/assets/", import.meta.url);
const sizes = readdirSync(directory).filter(file => /\.(js|css)$/.test(file)).map(file => ({
  file, bytes: gzipSync(readFileSync(new URL(file, directory))).length,
}));
function total(pattern) {
  const assets = sizes.filter(({ file }) => pattern.test(file));
  if (!assets.length) throw new Error(`Missing build output matching ${pattern}`);
  return assets.reduce((sum, { bytes }) => sum + bytes, 0);
}
const gzip = {
  StudioLobby: total(/^StudioLobby-.*\.js$/),
  StudioWorkbench: total(/^StudioWorkbench-.*\.js$/),
  AssetLibraryPage: total(/^AssetLibraryPage-.*\.js$/),
  SystemSettings: total(/^SystemSettingsLayout-.*\.js$/),
  js: total(/\.js$/),
  css: total(/\.css$/),
  ExportCompositionDialog: total(/^ExportCompositionDialog-.*\.js$/),
  InlinePromptOverlay: total(/^InlinePromptOverlay-.*\.js$/),
  lazy: Object.fromEntries(sizes.filter(({ file }) => /^(StudioProjectSource|EpisodeSourceView|ScriptHistory|SourceImportDialog)-/.test(file))
    .map(({ file, bytes }) => [file, bytes])),
};
console.log(JSON.stringify({ gzipBytes: gzip }, null, 2));
const caps = {
  StudioLobby: 25_000,
  StudioWorkbench: 180_000,
  AssetLibraryPage: 18_000,
  SystemSettings: 150_000,
  css: 42_000,
  js: 1_342_100,
};
for (const [name, cap] of Object.entries(caps)) {
  if (gzip[name] > cap) {
    console.error(`${name} exceeds gzip budget: ${gzip[name]} > ${cap} B`);
    process.exitCode = 1;
  }
}
