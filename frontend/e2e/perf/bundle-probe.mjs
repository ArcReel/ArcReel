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
  js: total(/\.js$/),
  css: total(/\.css$/),
  ExportCompositionDialog: total(/^ExportCompositionDialog-.*\.js$/),
  InlinePromptOverlay: total(/^InlinePromptOverlay-.*\.js$/),
  lazy: Object.fromEntries(sizes.filter(({ file }) => /^(StudioProjectSource|EpisodeSourceView|ScriptHistory|SourceImportDialog)-/.test(file))
    .map(({ file, bytes }) => [file, bytes])),
};
console.log(JSON.stringify({ gzipBytes: gzip }, null, 2));
if (gzip.StudioLobby > 25_000 || gzip.StudioWorkbench > 190_000 || gzip.AssetLibraryPage > 18_000 || gzip.css > 43_000) process.exitCode = 1;
