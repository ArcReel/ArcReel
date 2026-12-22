import { parse } from "yaml";
import { expect, it } from "vitest";
import { readFrontmatterIcon, resolveSkillIcon, writeFrontmatterIcon } from "./skill-icons";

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

it("overrides and clears merged metadata without changing the defaults", () => {
  const text = "---\ndefaults: &d {icon: camera}\nicon: mic\nmetadata:\n  <<: *d\n---\nBody";
  expect(readFrontmatterIcon(text)).toBe("camera");
  const changed = writeFrontmatterIcon(text, "film");
  expect(readFrontmatterIcon(changed)).toBe("film");
  for (const input of [text, changed]) {
    const cleared = writeFrontmatterIcon(input, null);
    expect(readFrontmatterIcon(cleared)).toBeNull();
    expect(parse(cleared.split("---")[1], { merge: true })).toEqual({
      defaults: { icon: "camera" }, metadata: { icon: null },
    });
  }
});

it.each([null, "film"])("preserves references to an anchored icon when setting %s", icon => {
  const text = "---\nname: demo\nicon: &choice camera\nextra: *choice\n---\nBody";
  const changed = writeFrontmatterIcon(text, icon);
  expect(parse(changed.split("---")[1]).extra).toBe("camera");
  expect(readFrontmatterIcon(changed)).toBe(icon);
});

it("respects explicit null and refuses to edit unresolved aliases", () => {
  expect(readFrontmatterIcon("---\nicon: camera\nmetadata: {icon: null}\n---\n")).toBeNull();
  const broken = "---\nicon: camera\nextra: *missing\n---\nBody";
  expect(readFrontmatterIcon(broken)).toBeNull();
  expect(writeFrontmatterIcon(broken, "film")).toBe(broken);
});
