import { build } from "esbuild";
import { copyFile, rm } from "node:fs/promises";

await rm("out", { recursive: true, force: true });
const node = { platform: "node", bundle: true, external: ["electron"] };
await Promise.all([
  build({
    ...node,
    entryPoints: ["src/main/index.ts"],
    format: "esm",
    outfile: "out/main/index.js",
  }),
  build({
    ...node,
    entryPoints: ["src/preload/index.ts"],
    format: "cjs",
    outfile: "out/preload/index.cjs",
  }),
  build({
    entryPoints: ["src/renderer/index.ts"],
    bundle: true,
    outfile: "out/renderer/index.js",
  }),
]);
for (const file of ["index.html", "style.css"]) {
  await copyFile("src/renderer/" + file, "out/renderer/" + file);
}
for (const file of ["logo.svg", "logo-light.svg"]) {
  await copyFile("../frontend/public/" + file, "out/renderer/" + file);
}
