import { expect, it } from "vitest";
import { readFrontmatterIcon, writeFrontmatterIcon } from "./skill-frontmatter";
import { resolveSkillIcon } from "./skill-icons";

it("edits metadata without touching comments, examples, line endings or the body", () => {
  const text = "\uFEFF---\r\nname: demo\r\ndescription: |\r\n  icon: code\r\nmetadata:\r\n  icon: ' MIC ' # keep\r\n---\r\nicon: scissors";
  expect(readFrontmatterIcon(text)).toBe("mic");
  const changed = writeFrontmatterIcon(text, "camera");
  expect(changed).toBe(text.replace("' MIC '", "camera"));
  const cleared = writeFrontmatterIcon(changed, null);
  expect(readFrontmatterIcon(cleared)).toBeNull();
  expect(cleared).toContain("# keep\r\n---\r\nicon: scissors");
});

it("does not rewrite unfinished YAML or infer an icon from a description", () => {
  const broken = "---\nname: [\n---\nexample";
  expect(writeFrontmatterIcon(broken, "film")).toBe(broken);
  const text = "---\ndescription: |\n  icon: film\n---\n";
  expect(readFrontmatterIcon(text)).toBeNull();
  expect(writeFrontmatterIcon(writeFrontmatterIcon(text, "music"), null)).toBe(text);
});

it("uses the same fallback for missing and unknown icons", () => {
  expect(resolveSkillIcon("story", "unknown")).toEqual(resolveSkillIcon("story"));
  expect(resolveSkillIcon("story", "camera").name).toBe("camera");
});

it("inserts at the indentation of the first root key", () => {
  const text = "---\n# header\n  name: lens-notes\n  description: Demo\n---\nBody";
  const changed = writeFrontmatterIcon(text, "camera");
  expect(changed).toBe(text.replace("Demo\n", "Demo\n  icon: camera\n"));
  expect(readFrontmatterIcon(changed)).toBe("camera");
});

it("inserts before the YAML end marker and preserves CRLF and the body", () => {
  const text = "---\r\nname: demo\r\n...\r\n---\r\nBody";
  const changed = writeFrontmatterIcon(text, "camera");
  expect(changed).toContain("icon: camera\r\n...\r\n---\r\nBody");
  expect(readFrontmatterIcon(changed)).toBe("camera");
});

it("prefers metadata.icon and clears both icon fields", () => {
  const text = "---\nicon: camera\nmetadata: {icon: mic, author: Jo}\n---\nBody";
  expect(readFrontmatterIcon(text)).toBe("mic");
  const changed = writeFrontmatterIcon(text, "film");
  expect(changed).toBe(text.replace("mic", "film"));
  const cleared = writeFrontmatterIcon(changed, null);
  expect(cleared).not.toContain("icon:");
  expect(cleared).toContain("author: Jo");
});

it.each([
  "defaults: &d {icon: camera}\nmetadata:\n  <<: *d",
  "metadata: {<<: {icon: camera}}",
  "icon: &choice camera\nextra: *choice",
  "metadata: &fields {icon: mic}",
  "metadata: *missing",
  "- name: demo",
])("leaves unsupported YAML unchanged: %s", source => {
  const text = "---\n" + source + "\n---\nBody";
  expect(writeFrontmatterIcon(text, "film")).toBe(text);
  expect(writeFrontmatterIcon(text, null)).toBe(text);
});

it("respects explicit null and refuses to edit unresolved aliases", () => {
  expect(readFrontmatterIcon("---\nicon: camera\nmetadata: {icon: null}\n---\n")).toBeNull();
  const broken = "---\nicon: camera\nextra: *missing\n---\nBody";
  expect(readFrontmatterIcon(broken)).toBeNull();
  expect(writeFrontmatterIcon(broken, "film")).toBe(broken);
});
