import { build } from "esbuild";
import { copyFile, rm } from "node:fs/promises";

await rm("out", { recursive: true, force: true });
const node = { platform: "node", bundle: true, packages: "external" };
await Promise.all([
  build({
    ...node,
    entryPoints: ["src/main/index.ts"],
    format: "esm",
    outfile: "out/main/index.js",
  }),
  build({
    ...node,
    entryPoints: ["src/preload/index.ts", "src/preload/workspace.ts"],
    format: "cjs",
    outdir: "out/preload",
    outExtension: { ".js": ".cjs" },
  }),
  build({
    entryPoints: ["src/renderer/index.ts"],
    bundle: true,
    outfile: "out/renderer/index.js",
  }),
]);
for (const file of ["index.html", "workspace.html", "style.css"]) {
  await copyFile("src/renderer/" + file, "out/renderer/" + file);
}
for (const file of ["logo.svg", "logo-light.svg"]) {
  await copyFile("../frontend/public/" + file, "out/renderer/" + file);
}
