import { execFileSync } from "node:child_process";
import { resolve } from "node:path";

export default function globalSetup() {
  execFileSync("pnpm", ["exec", "vite", "build"], {
    cwd: resolve(import.meta.dirname, "../.."),
    stdio: "inherit",
  });
}
