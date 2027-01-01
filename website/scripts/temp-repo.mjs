import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

export function tempRepo(t) {
  const root = mkdtempSync(join(tmpdir(), "arcreel-docs-test-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}
