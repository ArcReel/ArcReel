import { spawn } from "node:child_process";
import electron from "electron";

delete process.env.ELECTRON_RUN_AS_NODE;
const app = spawn(electron, [".", ...process.argv.slice(2)], {
  stdio: "inherit",
});
app.on("exit", (code) => {
  process.exitCode = code ?? 1;
});
