import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

for (const check of ["typecheck", "lint", "knip", "lint:deps"]) {
  const child = spawn(`pnpm ${check}`, { shell: true });
  for (const [input, output] of [[child.stdout, process.stdout], [child.stderr, process.stderr]]) {
    createInterface({ input }).on("line", (line) => output.write(`[${check}] ${line}\n`));
  }
  child.on("error", (error) => {
    console.error(`[${check}]`, error);
    process.exitCode = 1;
  });
  child.on("close", (code) => {
    if (code !== 0) process.exitCode = 1;
  });
}
